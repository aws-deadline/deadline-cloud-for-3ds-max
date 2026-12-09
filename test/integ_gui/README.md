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
4. Confirm the developer-license server has an interactive **3ds Max 2026**
   entitlement. Maya's successful Autodesk tunnel uses ports 27002 and 2702;
   using the same server does not prove a Max seat is available.
5. Push the test to the trusted development branch and run it on GitHub.
   Harvest `accessibility.txt` from that run to confirm the Max-specific window
   roles and names. Current selectors follow the actual shared-dialog title
   construction and Maya's Windows UIA roles; they need live Max validation.

The workflow is restricted to the canonical repository's trusted branches.
Pull requests and forks receive no installer or licensing access. License use
is serialized and tunnel teardown runs after failures or cancellation.

This first change leaves the existing CodeBuild tests in place. Wire the
reusable smoke workflow into the release dependency graph after the first
GitHub runner run proves installation, licensing and accessibility.

## Diagnostics

The pytest temporary directory retains `max_process.log`, `opener_status.txt`,
`mock_state.json`, the copied scene, and the job-history bundle. A failed test
also attempts a screenshot and PID-scoped accessibility dump. GitHub uploads
that directory on failure or cancellation. The test kills its own Max process
tree in a finalizer.

## References

* [Maya GUI tests](https://github.com/aws-deadline/deadline-cloud-for-maya/tree/mainline/test/integ_gui)
* [Maya Windows runner workflow](https://github.com/aws-deadline/deadline-cloud-for-maya/blob/mainline/.github/workflows/integ_gui_windows.yml)
