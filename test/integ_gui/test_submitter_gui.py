# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

"""One real-GUI submitter smoke test; no AWS account or renderer license required."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import sysconfig
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STARTUP_TIMEOUT = 240
SUBMISSION_TIMEOUT = 120


def build_max_environment(work_dir: Path, endpoint: str, config: Path) -> dict[str, str]:
    from deadline_test_fixtures.deadline_mock import build_mock_environment

    # Never hand the DCC the runner's OIDC credentials or AWS profile. Preserve
    # the Windows user profile because Autodesk Licensing uses it.
    base = {key: value for key, value in os.environ.items() if not key.upper().startswith("AWS_")}
    env = build_mock_environment(
        base, deadline_endpoint_url=endpoint, config_path=config, home_dir=work_dir / "home"
    )
    for key in ("HOME", "USERPROFILE"):
        if key in os.environ:
            env[key] = os.environ[key]
        else:
            env.pop(key, None)
    env.update(
        AWS_DISABLE_HOST_PREFIX_INJECTION="true",
        AWS_EC2_METADATA_DISABLED="true",
        AWS_CONFIG_FILE=str(work_dir / "empty_aws_config"),
        AWS_SHARED_CREDENTIALS_FILE=str(work_dir / "empty_aws_credentials"),
        DEADLINE_ENABLE_DEVELOPER_OPTIONS="false",
        QT_ACCESSIBILITY="1",
        MAX_GUI_REPO_ROOT=str(ROOT),
        MAX_GUI_SCENE_FILE=str(work_dir / "smoke.max"),
        MAX_GUI_STATUS_FILE=str(work_dir / "opener_status.txt"),
        MAX_GUI_PYTHON_VERSION=f"{sys.version_info.major}.{sys.version_info.minor}",
        MAX_GUI_PYTHONPATH=os.pathsep.join(
            [
                str(ROOT / "src"),
                str(ROOT / "src/deadline/max_submitter"),
                sysconfig.get_path("purelib"),
            ]
        ),
    )
    # These could activate customer submission hooks or shadow the tested code.
    for key in ("DEADLINE_HOOKS_DIR", "PYTHONPATH", "MAX_SUBMITTER"):
        env.pop(key, None)
    return env


def capture_diagnostics(pid: int, work_dir: Path) -> None:
    import xa11y

    try:
        trees = [app.dump(max_depth=12) for app in xa11y.App.list() if app.pid == pid]
        (work_dir / "accessibility.txt").write_text("\n\n".join(trees), encoding="utf-8")
        xa11y.screenshot().save_png(str(work_dir / "failure.png"))
    except Exception as error:
        print(f"Could not capture GUI diagnostics: {error!r}")


def test_submit_job_via_gui(tmp_path):
    # An explicitly selected GUI test must fail on a missing prerequisite, not
    # produce a green skipped job.
    assert sys.platform == "win32", "Run this suite on an interactive Windows desktop"
    from deadline_test_fixtures.deadline_mock import (
        MockDeadlineScenario,
        MockDeadlineServerProcess,
        write_deadline_config,
    )
    from deadline_test_fixtures.job_bundle import find_complete_job_bundle
    import yaml

    from ._pages import MaxSubmitterDialog, dismiss_privacy_dialog

    executable = Path(
        os.environ.get("MAX_GUI_EXECUTABLE", r"C:\Program Files\Autodesk\3ds Max 2026\3dsmax.exe")
    )
    assert executable.is_file(), f"GUI Max not found: {executable}; set MAX_GUI_EXECUTABLE"
    assert executable.name.lower() == "3dsmax.exe", "Use GUI 3dsmax.exe, not 3dsmaxbatch"
    shutil.copy2(
        ROOT / "test/integ/test_scripts/minimal_test/scene/test.max", tmp_path / "smoke.max"
    )
    config = tmp_path / "deadline.config"
    history = tmp_path / "job_history"

    # No attachments on this queue: Submit goes straight to the shared mock's
    # CreateJob validation without requiring S3 or any real AWS credentials.
    scenario = MockDeadlineScenario.without_job_attachments(response_delay_s=0.3)
    with MockDeadlineServerProcess(scenario) as server:
        backend = server.backend
        assert backend is not None and server.base_url is not None
        write_deadline_config(
            config, farm_id=backend.farm_id, queue_id=backend.queue_id, job_history_dir=history
        )
        env = build_max_environment(tmp_path, server.base_url, config)
        with (tmp_path / "max_process.log").open("wb") as log:
            proc = subprocess.Popen(
                [
                    str(executable),
                    "-q",
                    "-U",
                    "PythonHost",
                    str(Path(__file__).with_name("_opener.py")),
                ],
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
            )
        try:
            status = Path(env["MAX_GUI_STATUS_FILE"])
            deadline = time.monotonic() + STARTUP_TIMEOUT
            while not status.exists() and time.monotonic() < deadline:
                assert proc.poll() is None, f"Max exited during startup: {proc.returncode}"
                dismiss_privacy_dialog(proc.pid)
                time.sleep(1)
            assert status.exists(), "Max startup timed out; inspect licensing/startup diagnostics"
            report = status.read_text(encoding="utf-8")
            assert report.startswith("OK\n"), report

            dialog = MaxSubmitterDialog.wait_for(proc.pid)
            dialog.submit()
            deadline = time.monotonic() + SUBMISSION_TIMEOUT
            jobs = []
            while time.monotonic() < deadline:
                assert proc.poll() is None, f"Max exited during submission: {proc.returncode}"
                jobs = backend.resources["jobs"]
                if jobs and backend.call_counts.get("GetJob", 0):
                    break
                time.sleep(0.5)
            assert len(jobs) == 1, f"Expected one mock job, got {len(jobs)}"
            assert backend.call_counts.get("CreateJob") == 1
            assert backend.call_counts.get("GetJob", 0) >= 1
            assert not backend.unmatched_requests, backend.unmatched_requests
            dialog.wait_submission_complete(proc.pid, timeout=SUBMISSION_TIMEOUT)
            job = jobs[0]
            assert job["lifecycleStatus"] == "CREATE_COMPLETE"
            assert Path(job["parameters"]["MaxSceneFile"]["path"]) == tmp_path / "smoke.max"

            bundle = find_complete_job_bundle(history)
            assert bundle is not None, f"No complete job bundle under {history}"
            template = yaml.safe_load((bundle / "template.yaml").read_text(encoding="utf-8"))
            assert template == yaml.safe_load(job["template"])
            assert template["steps"], "Submitter emitted no render steps"
            parameters = yaml.safe_load(
                (bundle / "parameter_values.yaml").read_text(encoding="utf-8")
            )["parameterValues"]
            assert (
                Path(next(p["value"] for p in parameters if p["name"] == "MaxSceneFile"))
                == tmp_path / "smoke.max"
            )
        except BaseException:
            capture_diagnostics(proc.pid, tmp_path)
            raise
        finally:
            try:
                (tmp_path / "mock_state.json").write_text(
                    json.dumps(backend.snapshot(), indent=2), encoding="utf-8"
                )
            finally:
                # Even a failed mock-state capture must release the license.
                # Kill only the process tree started by this test.
                if proc.poll() is None:
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        capture_output=True,
                        check=False,
                    )
                    proc.wait(timeout=30)
