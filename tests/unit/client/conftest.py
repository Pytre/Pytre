"""
Fixtures of every client test.
"""

import gc
import tkinter as tk

import pytest

from Pytre_Core.updater import Release, Updater


@pytest.fixture(scope="session")
def tk_interpreter():
    """One hidden Tk root for every test of a process: creating one per test reads Tcl's scripts each time,
    several dozen files, for nothing"""
    interpreter = tk.Tk()
    interpreter.withdraw()
    yield interpreter
    interpreter.destroy()
    gc.collect()


@pytest.fixture
def root(tk_interpreter):
    """A hidden window of its own for each test, destroyed with all it holds after the test"""
    window = tk.Toplevel(tk_interpreter)
    window.withdraw()
    yield window
    window.destroy()
    # a tk.StringVar can form a reference cycle with the widget tree: without an explicit collect, it can outlive its
    # widgets and be __del__'d much later, surfacing as an unrelated warning in a totally different test
    gc.collect()


@pytest.fixture(autouse=True)
def never_touch_the_running_executable(monkeypatch):
    """A test patching the Updater where the code no longer looks it up (code moved to another module) would
    otherwise run the real one: rename sys.executable - the Python interpreter of the tests - or reach GitHub"""

    def refuse(*_args, **_kwargs):
        raise AssertionError("A client test reached the real Updater: patch it where the code looks it up")

    started = ("restart", "check_starts")
    swapped = ("install", "cleanup_previous", "cleanup_contents_folders", "extract_onedir")
    for name in started + swapped:
        monkeypatch.setattr(Updater, name, staticmethod(refuse))
    monkeypatch.setattr(Updater, "find_update", refuse)
    monkeypatch.setattr(Release, "download_update", refuse)
