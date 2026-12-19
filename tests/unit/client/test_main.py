"""
Tests for Pytre_Client/__main__.py, started in a process of its own as the updater starts a downloaded version
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from Pytre_Core.updater import STARTUP_CHECK_ARG

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]


def test_startup_check_exits_without_starting_the_app(isolated_user_folders):
    """The app itself never starts: no user folder is prepared, and no window could open without a display"""
    env = {**os.environ, "DISPLAY": "", "WAYLAND_DISPLAY": ""}

    result = subprocess.run(
        [sys.executable, "-m", "Pytre_Client", STARTUP_CHECK_ARG, "--unknown-option"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert not isolated_user_folders.config.exists()
