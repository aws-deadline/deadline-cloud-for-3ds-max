# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

"""
Tests for deadline.max_adaptor.MaxAdaptor.__main__
"""

import runpy
from unittest.mock import patch

import pytest


# The package's __init__ imports __main__ for the console script, so runpy warns that the module
# is already loaded, exactly as `python -m deadline.max_adaptor.MaxAdaptor` does.
@pytest.mark.filterwarnings("ignore:.*found in sys.modules after import of package:RuntimeWarning")
@patch("openjd.adaptor_runtime.EntryPoint")
def test_running_the_package_starts_the_adaptor_once(mock_entry_point) -> None:
    """GitHub issue #317: ``python -m deadline.max_adaptor.MaxAdaptor`` (how the background
    daemon is started) called main() twice, so the daemon process never exited."""
    with pytest.raises(SystemExit) as exit_info:
        # alter_sys=True installs the module as sys.modules["__main__"], as `python -m` does;
        # main() reads __package__ from there.
        runpy.run_module("deadline.max_adaptor.MaxAdaptor", run_name="__main__", alter_sys=True)

    assert exit_info.value.code == 0
    mock_entry_point.return_value.start.assert_called_once_with(reentry_exe=None)
