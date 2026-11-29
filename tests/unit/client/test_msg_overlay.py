"""
Tests for Pytre_Client/MsgOverlay.py

The overlay follows the size of its parent window by a <Configure> binding: it must add it to the other bindings of
the window (e.g. the one remembering its geometry, see ui_window_state.py) and remove only its own once destroyed.
Against a real (hidden) Tk window, since a display is available.
"""

import tkinter as tk

import pytest

from Pytre_Client.MsgOverlay import MsgOverlay


@pytest.fixture
def root():
    r = tk.Tk()
    r.withdraw()
    yield r
    r.destroy()


@pytest.fixture
def window(root):
    return tk.Toplevel(root)


def configure_script(window: tk.Misc) -> str:
    return window.bind("<Configure>")


@pytest.mark.unit
def test_overlay_adds_its_binding_to_the_ones_of_the_window(window):
    own_id = window.bind("<Configure>", lambda _: None, add="+")

    MsgOverlay(window)

    assert own_id in configure_script(window)
    assert configure_script(window).count("if {") == 2  # the window's and the overlay's


@pytest.mark.unit
def test_overlay_removes_only_its_binding_once_destroyed(window):
    own_id = window.bind("<Configure>", lambda _: None, add="+")
    overlay = MsgOverlay(window)

    overlay.hide(destroy=True)

    assert own_id in configure_script(window)
    assert configure_script(window).count("if {") == 1


@pytest.mark.unit
def test_overlays_one_after_the_other_leave_no_binding_behind(window):
    for _ in range(3):
        MsgOverlay(window).hide(destroy=True)

    assert configure_script(window) == ""
