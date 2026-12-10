# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

"""PID-scoped submitter page object, following the Maya GUI harness."""

from __future__ import annotations

import time

import xa11y
from deadline_test_fixtures.xa11y import SharedSubmitterDialog


def dismiss_privacy_dialog(pid: int) -> None:
    """Complete Autodesk's first-run prompt without opting into optional data use."""
    try:
        for app in xa11y.App.list():
            if app.pid != pid:
                continue
            privacy = app.locator(
                'dialog[name="Privacy Settings"], window[name="Privacy Settings"]'
            )
            if not privacy.exists():
                continue
            for label in ("Help develop new products and services", "Personalize our offers"):
                checkbox = privacy.descendant(f'check_box[name="{label}"]')
                if checkbox.element().checked == "on":
                    checkbox.toggle()
                assert checkbox.element().checked == "off", f"Could not disable {label}"
            privacy.descendant('button[name="OK"]').press()
            print("Confirmed Autodesk privacy settings with optional data collection disabled")
    except xa11y.XA11yError:
        pass  # The prompt can disappear between discovering it and resolving its controls.


class MaxSubmitterDialog(SharedSubmitterDialog):
    @classmethod
    def wait_for(cls, pid: int, timeout: float = 120) -> MaxSubmitterDialog:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                for app in xa11y.App.list():
                    if app.pid != pid:
                        continue
                    window = app.locator(
                        'window[name^="Deadline Cloud 3dsMax Submitter"], '
                        'dialog[name^="Deadline Cloud 3dsMax Submitter"]'
                    )
                    if window.exists():
                        return cls(window, app_root=app)
            except xa11y.XA11yError:
                pass  # UIA can be unavailable while Max is constructing windows.
            time.sleep(0.5)
        raise TimeoutError(f"No submitter dialog for Max PID {pid} within {timeout}s")

    def submit(self) -> None:
        loading = self._descendant(
            self.root,
            'static_text[name^="Loading Queue Environments"], '
            'static_text[name^="Reloading Queue Environments"]',
        )
        loading.wait_hidden(timeout=60)
        button = self.button("Submit")
        button.wait_visible(timeout=60)
        button.wait_enabled(timeout=60)
        button.press()

    @staticmethod
    def wait_submission_complete(pid: int, timeout: float = 120) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                for app in xa11y.App.list():
                    if (
                        app.pid == pid
                        and app.locator('static_text[name="Submission complete"]').exists()
                    ):
                        return
            except xa11y.XA11yError:
                pass  # UIA can be unavailable while the submission progress dialog closes.
            time.sleep(0.5)
        raise TimeoutError("Submitter did not show 'Submission complete'")
