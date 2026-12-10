# 3ds Max submitter GUI smoke test

This suite follows Maya's `test/integ_gui` harness. It starts interactive
`3dsmax.exe` with the checked-out submitter, opens a temporary copy of the
existing Scanline scene, and presses **Submit** through xa11y. It requires:

* The GUI reports **Submission complete**.
* Exactly one `CreateJob` request succeeds against the shared mock Deadline
  service; its OpenJD template and parameter values pass model validation.
* The submitted scene is the temporary test scene.
* The saved job-history bundle matches the submitted template and scene path.
* Every Deadline request has a matching mock route.

The mock queue has no job attachments. This first smoke test covers GUI
submission and bundle creation; uploading attachments, editing job-specific
controls, and rendering the bundle through the adaptor are follow-ups.

## Run

Use a logged-in Windows desktop with **3ds Max 2026** installed and licensed
for interactive use. The test interpreter is Python 3.11, matching Max 2026.
The existing `3dsmaxbatch` CodeBuild environment does not provide an
interactive desktop.

```powershell
$env:MAX_GUI_EXECUTABLE = "C:\Program Files\Autodesk\3ds Max 2026\3dsmax.exe"
hatch run integ-gui:test --basetemp "$env:TEMP\max-gui-smoke" -rA
```

Choose a disposable `--basetemp` directory: pytest removes it before running.
Dependencies are installed in Hatch's environment, not in Max's Python.
Max loads its own Qt and the test environment's Deadline client dependencies.
No developer submitter install or real AWS farm is required.

Each run copies the fixture scene and writes its output paths to the temporary
directory. It preserves the Windows user profile and Autodesk licensing
configuration. It removes inherited AWS credentials from the Max process,
selects a temporary Deadline configuration and the loopback mock endpoint,
and disables submission hooks and update notifications.

## GitHub-hosted Windows runner

`.github/workflows/submitter_gui_tests.yml` uses `windows-latest`, matching the
Maya Windows GUI workflow. It installs full Max 2026 from the private installer
bucket, verifies the bucket owner and the archive checksum, configures Autodesk
network licensing, forwards the license manager and vendor-daemon ports through
SSM, and runs this test serially. It accepts an exact release `tag` when called
as a reusable workflow.

Before running it:

1. Create the shared `feature/ci-tests` branch and grant the canonical
   repository's `mainline` and `feature/ci-tests` branches access to the private
   CI resources through GitHub OIDC.
2. Provision these repository secrets using the existing shared runner setup:
   `AWS_OIDC_ROLE_ARN`, `AWS_REGION`, `INSTALLER_BUCKET`,
   `INSTALLER_BUCKET_EXPECTED_OWNER`, `LICENSE_ROLE_ARN`, and
   `BASTION_INSTANCE_TAG`. Keep private resource values out of public files.
3. Stage the scanned `3dsmax/2026/3dsMax2026.zip` installer in that bucket.
   It must match `MAX_CHECKSUMS["2026"]["windows"]` in `pipeline/setup-runner.py`.
   Verify that the GitHub runner role can read this object.
4. Ensure the developer-license server has an interactive **3ds Max 2026**
   entitlement. The Autodesk tunnel forwards ports 27002 and 2702.
5. Push the test to `feature/ci-tests` to trigger the workflow. The workflow also
   runs on `mainline`; manual runs must select one of these trusted branches.

The workflow is restricted to the canonical repository's trusted branches.
Pull requests and forks receive no installer or licensing access. License use
is serialized with `queue: max`, allowing up to 100 pending jobs without newer
pushes replacing a queued release test. Tunnel teardown runs after failures or
cancellation.

The [Windows validation run](https://github.com/aws-deadline/deadline-cloud-for-3ds-max/actions/runs/48418340010)
passed with Max 2026 and Python 3.11, including installation, interactive
licensing, GUI submission, saved-bundle validation, and tunnel cleanup.
The harness handles Autodesk's first-run Privacy Settings dialog with optional
data collection disabled.

The release workflow calls this reusable workflow with the exact tag from
`TagRelease`, alongside the existing CodeBuild integration tests after unit
tests pass. `PreRelease` requires both suites to pass before building release
artifacts or publishing packages. GitHub release creation also requires
`BuildAndStageInstallers` to succeed; CodeArtifact and PyPI publication follow
the GitHub release. Release reruns must select `mainline` and provide a tag that
contains the GUI harness.

## Diagnostics

The pytest temporary directory retains `max_process.log`, `opener_status.txt`,
`mock_state.json`, the copied scene, and the job-history bundle. A failed test
also attempts a screenshot and PID-scoped accessibility dump. GitHub uploads
that directory and Autodesk setup logs on failure or cancellation. The test
kills its own Max process tree in a finalizer.

## References

* [Maya GUI tests](https://github.com/aws-deadline/deadline-cloud-for-maya/tree/mainline/test/integ_gui)
* [Maya Windows runner workflow](https://github.com/aws-deadline/deadline-cloud-for-maya/blob/mainline/.github/workflows/integ_gui_windows.yml)
