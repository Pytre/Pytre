"""
Fixtures of every client test.
"""

import pytest

from Pytre_Core.updater import Release, Updater


@pytest.fixture(autouse=True)
def never_touch_the_running_executable(monkeypatch):
    """A test patching the Updater where the code no longer looks it up (code moved to another module) would
    otherwise run the real one: rename sys.executable - the Python interpreter of the tests - or reach GitHub"""

    def refuse(*_args, **_kwargs):
        raise AssertionError("A client test reached the real Updater: patch it where the code looks it up")

    for name in ("install", "restart", "cleanup_previous", "cleanup_contents_folders", "extract_onedir"):
        monkeypatch.setattr(Updater, name, staticmethod(refuse))
    monkeypatch.setattr(Updater, "find_update", refuse)
    monkeypatch.setattr(Release, "download_update", refuse)
