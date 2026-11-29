"""
Tests for Pytre_Client/ui_window_state.py

Geometry and its placement on a screen are pure logic. RememberedWindow is tested against a fake window behaving as
Tk does under Windows (maximized by its state, which deiconify() sets back to normal) or under X11 (maximized by the
attribute -zoomed, its state staying normal), with the screen of the window given by the test.
"""

import logging
import sys
from types import SimpleNamespace
from typing import cast

import pytest
import tkinter as tk

import Pytre_Client.ui_window_state as ui_window_state
from Pytre_Client.ui_window_state import (
    EDGE_TOLERANCE,
    Geometry,
    RememberedWindow,
    is_window_zoomed,
    screen_of,
    zoom_window,
)
from Pytre_Core.user_prefs import PrefEnum, UserPrefs, WindowState

SCREEN = Geometry(width=1920, height=1040, x=0, y=0)  # work area of a 1920x1080 screen, without its taskbar


class FakeTk:
    def __init__(self, windowing_system: str) -> None:
        self.windowing_system = windowing_system

    def call(self, *args: str) -> str:
        assert args == ("tk", "windowingsystem")
        return self.windowing_system

    @staticmethod
    def getboolean(value: object) -> bool:
        return bool(value)


class FakeWindow:
    """A hidden window as Tk gives it under `windowing_system`, recording the calls changing it"""

    def __init__(self, windowing_system: str = "win32", geometry: str = "1100x750+410+145") -> None:
        self.tk = FakeTk(windowing_system)
        self.calls: list[tuple] = []
        self.bindings: list[tuple] = []
        self._geometry = geometry
        self._state = "withdrawn"
        self._zoomed_attribute = False

    def bind(self, sequence: str, func, add: str | None = None) -> str:
        self.bindings.append((sequence, func, add))
        return "bind_id"

    def geometry(self, value: str | None = None) -> str:
        if value is None:
            return self._geometry

        self.calls.append(("geometry", value))
        self._geometry = value
        return ""

    def state(self, value: str | None = None) -> str:
        if value is None:
            return self._state

        self.calls.append(("state", value))
        self._state = value
        return ""

    def attributes(self, name: str, value: object = None) -> object:
        assert name == "-zoomed"
        if value is None:
            return self._zoomed_attribute

        self.calls.append(("attributes", name, value))
        self._zoomed_attribute = bool(value)
        return ""

    def deiconify(self) -> None:
        self.calls.append(("deiconify",))
        self._state = "normal"  # under Windows, a maximized window too

    def winfo_screenwidth(self) -> int:
        return 2560

    def winfo_screenheight(self) -> int:
        return 1440

    # what the user does
    def moved_to(self, geometry: str, state: str = "normal") -> None:
        self._geometry, self._state = geometry, state

    def configured(self) -> tk.Event:
        return cast(tk.Event, SimpleNamespace(widget=self))


@pytest.fixture
def prefs() -> UserPrefs:
    return UserPrefs()  # in the folders isolated for every unit test


@pytest.fixture
def screen(monkeypatch) -> list[tuple[int, int]]:
    """SCREEN as the screen of every window. Returns the points it was asked for."""
    asked: list[tuple[int, int]] = []

    def fake_screen_of(_window, x: int, y: int) -> Geometry:
        asked.append((x, y))
        return SCREEN

    monkeypatch.setattr(ui_window_state, "screen_of", fake_screen_of)
    return asked


def remembered(window: FakeWindow, prefs: UserPrefs) -> RememberedWindow:
    return RememberedWindow(cast(tk.Toplevel, window), prefs)


def remember_geometry(prefs: UserPrefs, geometry: str, state: WindowState = WindowState.NORMAL) -> None:
    prefs.set(PrefEnum.WINDOW_GEOMETRY, geometry, save=False)
    prefs.set(PrefEnum.WINDOW_STATE, state, save=False)


# ------------------------------------------------------------------------------
# Geometry
# ------------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    "tk_geometry, expected",
    [
        ("1100x750+410+145", Geometry(width=1100, height=750, x=410, y=145)),
        ("800x600+-8+-8", Geometry(width=800, height=600, x=-8, y=-8)),
        ("1280x1024+-1920+0", Geometry(width=1280, height=1024, x=-1920, y=0)),
    ],
)
def test_geometry_from_tk_reads_it_back_and_forth(tk_geometry, expected):
    geometry = Geometry.from_tk(tk_geometry)

    assert geometry == expected
    assert geometry is not None and geometry.to_tk() == tk_geometry


@pytest.mark.unit
@pytest.mark.parametrize("tk_geometry", ["", "1100x750", "+410+145", "0x750+410+145", "1100x750-8+0", "abc"])
def test_geometry_from_tk_is_none_for_what_tk_doesnt_give(tk_geometry):
    assert Geometry.from_tk(tk_geometry) is None


@pytest.mark.unit
@pytest.mark.parametrize(
    "geometry, expected",
    [
        (Geometry(width=1100, height=750, x=410, y=145), True),
        (Geometry(width=1920, height=1040, x=0, y=0), True),
        (Geometry(width=960, height=1040, x=-7, y=0), True),  # snapped to the left edge, invisible borders
        (Geometry(width=960, height=1040, x=-EDGE_TOLERANCE - 1, y=0), False),
        (Geometry(width=1100, height=750, x=1000, y=145), False),  # overflowing to the right
        (Geometry(width=1100, height=750, x=410, y=500), False),  # overflowing at the bottom
    ],
)
def test_geometry_is_inside_an_area_by_the_tolerance_at_most(geometry, expected):
    assert geometry.is_inside(SCREEN) is expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "geometry, expected",
    [
        (Geometry(width=1920, height=1040, x=5000, y=5000), True),  # wherever it is
        (Geometry(width=1921, height=600, x=0, y=0), False),
        (Geometry(width=800, height=1041, x=0, y=0), False),
    ],
)
def test_geometry_fits_in_an_area_by_its_size_only(geometry, expected):
    assert geometry.fits_in(SCREEN) is expected


@pytest.mark.unit
def test_geometry_centered_in_an_area_keeps_its_size():
    area = Geometry(width=1280, height=1000, x=-1280, y=40)

    centered = Geometry(width=1080, height=800, x=0, y=0).centered_in(area)

    assert centered == Geometry(width=1080, height=800, x=-1180, y=140)


@pytest.mark.unit
def test_placed_on_its_screen_as_remembered():
    geometry = Geometry(width=1100, height=750, x=410, y=145)

    assert geometry.placed_on(SCREEN) == geometry


@pytest.mark.unit
def test_placed_on_its_screen_centered_when_partly_on_it():
    """e.g. on a screen of another resolution, the window overflowing it"""
    geometry = Geometry(width=1100, height=750, x=1500, y=145)

    assert geometry.placed_on(SCREEN) == Geometry(width=1100, height=750, x=410, y=145)


@pytest.mark.unit
def test_placed_on_the_nearest_screen_centered_when_its_screen_is_unplugged():
    """Its external screen unplugged, a window remembered on it is centered on the nearest one, the laptop's"""
    on_external_screen = Geometry(width=1100, height=750, x=2300, y=200)

    assert on_external_screen.placed_on(SCREEN) == Geometry(width=1100, height=750, x=410, y=145)


@pytest.mark.unit
def test_placed_on_its_screen_nowhere_when_larger_than_it():
    geometry = Geometry(width=2400, height=1300, x=0, y=0)

    assert geometry.placed_on(SCREEN) is None


# ------------------------------------------------------------------------------
# Screens and maximized windows
# ------------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.skipif(sys.platform == "win32", reason="under Windows each screen plugged in is asked for")
def test_screen_of_a_point_outside_windows_is_the_screen_tk_knows():
    window = cast(tk.Misc, FakeWindow(windowing_system="x11"))

    assert screen_of(window, 3000, 2000) == Geometry(width=2560, height=1440, x=0, y=0)


@pytest.mark.unit
@pytest.mark.parametrize("windowing_system", ["win32", "x11"])
def test_zoom_window_shows_a_hidden_window_maximized(windowing_system):
    window = FakeWindow(windowing_system)

    zoom_window(cast(tk.Toplevel, window))

    assert is_window_zoomed(cast(tk.Toplevel, window))
    if windowing_system == "x11":
        assert window.calls == [("attributes", "-zoomed", True), ("deiconify",)]
    else:
        assert window.calls == [("state", "zoomed")]  # no deiconify(), which would unzoom it


@pytest.mark.unit
def test_is_window_zoomed_under_x11_by_its_attribute_only():
    window = FakeWindow("x11")
    window.moved_to("2560x1400+0+0", state="normal")

    assert not is_window_zoomed(cast(tk.Toplevel, window))

    window._zoomed_attribute = True
    assert is_window_zoomed(cast(tk.Toplevel, window))


# ------------------------------------------------------------------------------
# RememberedWindow - restore
# ------------------------------------------------------------------------------


@pytest.mark.unit
def test_follows_the_window_with_a_binding_added_to_the_others(prefs):
    window = FakeWindow()

    remembered(window, prefs)

    assert [(sequence, add) for sequence, _, add in window.bindings] == [("<Configure>", "+")]


@pytest.mark.unit
def test_restore_without_geometry_remembered_shows_the_window_as_placed(prefs, screen):
    window = FakeWindow()

    remembered(window, prefs).restore()

    assert window.calls == [("deiconify",)]
    assert window.geometry() == "1100x750+410+145"
    assert screen == []


@pytest.mark.unit
def test_restore_gives_the_window_its_geometry_remembered_then_shows_it(prefs, screen):
    remember_geometry(prefs, "1280x900+300+80")
    window = FakeWindow()

    remembered(window, prefs).restore()

    assert window.calls == [("geometry", "1280x900+300+80"), ("deiconify",)]
    assert screen == [(300, 80)]  # the screen of its top left corner


@pytest.mark.unit
@pytest.mark.usefixtures("screen")
def test_restore_centers_a_window_partly_off_its_screen(prefs):
    remember_geometry(prefs, "1100x750+1500+145")
    window = FakeWindow()

    remembered(window, prefs).restore()

    assert window.geometry() == "1100x750+410+145"


@pytest.mark.unit
@pytest.mark.usefixtures("screen")
def test_restore_keeps_the_placement_of_a_window_larger_than_its_screen(prefs):
    remember_geometry(prefs, "2400x1300+0+0")
    window = FakeWindow()

    remembered(window, prefs).restore()

    assert window.calls == [("deiconify",)]


@pytest.mark.unit
def test_restore_keeps_the_placement_when_the_screen_is_unknown(prefs, monkeypatch, caplog):
    def no_screen(*_args):
        raise OSError("no screen")

    monkeypatch.setattr(ui_window_state, "screen_of", no_screen)
    remember_geometry(prefs, "1280x900+300+80")
    window = FakeWindow()

    with caplog.at_level(logging.WARNING):
        remembered(window, prefs).restore()

    assert window.calls == [("deiconify",)]
    assert "no screen" in caplog.text


@pytest.mark.unit
@pytest.mark.usefixtures("screen")
@pytest.mark.parametrize("windowing_system", ["win32", "x11"])
def test_restore_shows_a_window_closed_maximized_at_once_maximized(prefs, windowing_system):
    remember_geometry(prefs, "1280x900+300+80", WindowState.ZOOMED)
    window = FakeWindow(windowing_system)

    remembered(window, prefs).restore()

    assert window.calls[0] == ("geometry", "1280x900+300+80")  # its size once restored
    assert is_window_zoomed(cast(tk.Toplevel, window))
    if windowing_system == "win32":
        assert ("deiconify",) not in window.calls  # it would unzoom the window


@pytest.mark.unit
def test_restore_unchecked_ignores_what_was_remembered(prefs, screen):
    remember_geometry(prefs, "1280x900+300+80", WindowState.ZOOMED)
    prefs.set(PrefEnum.WINDOW_REMEMBER, False, save=False)
    window = FakeWindow()

    remembered(window, prefs).restore()

    assert window.calls == [("deiconify",)]
    assert screen == []


# ------------------------------------------------------------------------------
# RememberedWindow - remember
# ------------------------------------------------------------------------------


@pytest.mark.unit
def test_remember_the_last_geometry_of_the_window(prefs):
    window = FakeWindow()
    window_remembered = remembered(window, prefs)
    window.moved_to("1300x800+100+50")
    window_remembered._on_configure(window.configured())

    window_remembered.remember()

    assert prefs.get(PrefEnum.WINDOW_GEOMETRY) == "1300x800+100+50"
    assert prefs.get(PrefEnum.WINDOW_STATE) is WindowState.NORMAL


@pytest.mark.unit
@pytest.mark.parametrize("windowing_system", ["win32", "x11"])
def test_remember_a_maximized_window_with_its_geometry_before(prefs, windowing_system):
    """Maximized, a window gives the size of the screen: opened again, once restored it would fill the screen"""
    window = FakeWindow(windowing_system)
    window_remembered = remembered(window, prefs)
    window.moved_to("1300x800+100+50")
    window_remembered._on_configure(window.configured())

    if windowing_system == "x11":
        window.moved_to("1920x1040+0+0", state="normal")
        window._zoomed_attribute = True
    else:
        window.moved_to("1920x1040+-8+-8", state="zoomed")
    window_remembered._on_configure(window.configured())
    window_remembered.remember()

    assert prefs.get(PrefEnum.WINDOW_GEOMETRY) == "1300x800+100+50"
    assert prefs.get(PrefEnum.WINDOW_STATE) is WindowState.ZOOMED


@pytest.mark.unit
def test_remember_a_minimized_window_as_a_normal_one(prefs):
    window = FakeWindow()
    window_remembered = remembered(window, prefs)
    window.moved_to("1300x800+100+50")
    window_remembered._on_configure(window.configured())
    window.moved_to("1300x800+-32000+-32000", state="iconic")
    window_remembered._on_configure(window.configured())

    window_remembered.remember()

    assert prefs.get(PrefEnum.WINDOW_GEOMETRY) == "1300x800+100+50"
    assert prefs.get(PrefEnum.WINDOW_STATE) is WindowState.NORMAL


@pytest.mark.unit
@pytest.mark.usefixtures("screen")
def test_remember_a_window_opened_maximized_with_its_geometry_restored(prefs):
    """Opened maximized then closed, the window never had a normal geometry to follow"""
    remember_geometry(prefs, "1280x900+300+80", WindowState.ZOOMED)
    window = FakeWindow()
    window_remembered = remembered(window, prefs)
    window_remembered.restore()
    window.moved_to("1920x1040+-8+-8", state="zoomed")
    window_remembered._on_configure(window.configured())

    window_remembered.remember()

    assert prefs.get(PrefEnum.WINDOW_GEOMETRY) == "1280x900+300+80"
    assert prefs.get(PrefEnum.WINDOW_STATE) is WindowState.ZOOMED


@pytest.mark.unit
def test_remember_without_any_geometry_followed_takes_the_one_of_the_window(prefs):
    window = FakeWindow(geometry="1100x750+410+145")

    remembered(window, prefs).remember()

    assert prefs.get(PrefEnum.WINDOW_GEOMETRY) == "1100x750+410+145"


@pytest.mark.unit
def test_remember_ignores_the_configure_of_the_widgets_of_the_window(prefs):
    window = FakeWindow()
    window_remembered = remembered(window, prefs)
    window.moved_to("1300x800+100+50")
    window_remembered._on_configure(window.configured())
    window.moved_to("200x30+5+5")  # what the geometry of a widget could look like, never read
    window_remembered._on_configure(cast(tk.Event, SimpleNamespace(widget=object())))
    window.moved_to("1300x800+100+50", state="zoomed")

    window_remembered.remember()

    assert prefs.get(PrefEnum.WINDOW_GEOMETRY) == "1300x800+100+50"


@pytest.mark.unit
def test_remember_unchecked_forgets_the_window(prefs):
    remember_geometry(prefs, "1280x900+300+80", WindowState.ZOOMED)
    prefs.set(PrefEnum.WINDOW_REMEMBER, False, save=False)
    window = FakeWindow()

    remembered(window, prefs).remember()

    assert prefs.get(PrefEnum.WINDOW_GEOMETRY) == ""
    assert prefs.get(PrefEnum.WINDOW_STATE) is WindowState.NORMAL


@pytest.mark.unit
def test_remember_leaves_the_saving_to_the_caller(prefs):
    window = FakeWindow()

    remembered(window, prefs).remember()

    assert not prefs.file.exists()
