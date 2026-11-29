"""Size, position and state of a window remembered in the user's preferences: the window opens again as it was
closed, recentered when it no longer fits on its screen (e.g. a laptop without its external screen)"""

import logging
import sys
import tkinter as tk
from dataclasses import dataclass

from Pytre_Core import utils
from Pytre_Core.user_prefs import GEOMETRY_PATTERN, PrefEnum, UserPrefs, WindowState

EDGE_TOLERANCE = 10  # px a window may overflow its screen by, e.g. the invisible borders of Windows 10 and 11


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    utils.log(msg, level=level, sublogger=sublogger)


@dataclass(frozen=True)
class Geometry:
    """A rectangle of the screen in px: the size and position of a window, or the work area of a screen"""

    width: int
    height: int
    x: int
    y: int

    @classmethod
    def from_tk(cls, geometry: str) -> Geometry | None:
        """`geometry` as Tk gives it, "<width>x<height>+<x>+<y>", or None if it isn't one"""
        match = GEOMETRY_PATTERN.fullmatch(geometry)
        if not match:
            return None

        width, height, x, y = (int(value) for value in match.groups())
        return cls(width=width, height=height, x=x, y=y)

    def to_tk(self) -> str:
        return f"{self.width}x{self.height}+{self.x}+{self.y}"

    def is_inside(self, area: Geometry, tolerance: int = EDGE_TOLERANCE) -> bool:
        """Whether this rectangle is entirely in `area`, overflowing it by `tolerance` at most"""
        return (
            self.x >= area.x - tolerance
            and self.y >= area.y - tolerance
            and self.x + self.width <= area.x + area.width + tolerance
            and self.y + self.height <= area.y + area.height + tolerance
        )

    def fits_in(self, area: Geometry) -> bool:
        """Whether this size isn't larger than `area`, wherever it is"""
        return self.width <= area.width and self.height <= area.height

    def centered_in(self, area: Geometry) -> Geometry:
        x = area.x + (area.width - self.width) // 2
        y = area.y + (area.height - self.height) // 2
        return Geometry(width=self.width, height=self.height, x=x, y=y)

    def placed_on(self, area: Geometry) -> Geometry | None:
        """Where to open a window remembered at this geometry, `area` the work area of the screen of its top left
        corner: as remembered when entirely in it, centered in it when partly only but not larger than it, None when
        larger - the window then opens as by default"""
        if self.is_inside(area):
            return self

        if self.fits_in(area):
            return self.centered_in(area)

        return None


class RememberedWindow:
    """Size, position and state of `window` kept in `user_prefs` while the option to remember them is checked.
    Follows the last geometry of the window neither maximized nor minimized: maximized, a window gives the size of
    the screen, and opened again it would fill the screen once restored."""

    def __init__(self, window: tk.Tk | tk.Toplevel, user_prefs: UserPrefs) -> None:
        self._window = window
        self._prefs = user_prefs
        self._normal_geometry: str = ""

        window.bind("<Configure>", self._on_configure, add="+")

    @property
    def enabled(self) -> bool:
        return self._prefs.get(PrefEnum.WINDOW_REMEMBER)

    def remember(self) -> None:
        """Sets the geometry and state of the window in the preferences, without saving them: the caller saves them
        with its own ones. Unchecked, the option forgets them."""
        if not self.enabled:
            self._prefs.set(PrefEnum.WINDOW_GEOMETRY, "", save=False)
            self._prefs.set(PrefEnum.WINDOW_STATE, WindowState.NORMAL, save=False)
            return

        state = WindowState.ZOOMED if is_window_zoomed(self._window) else WindowState.NORMAL  # minimized: as normal
        geometry = self._normal_geometry or self._window.geometry()

        self._prefs.set(PrefEnum.WINDOW_GEOMETRY, geometry, save=False)
        self._prefs.set(PrefEnum.WINDOW_STATE, state, save=False)

    def restore(self) -> None:
        """Shows the window as it was closed, in place of deiconify(): its size and position remembered, unless it's
        larger than its screen (it keeps the ones it was given), then at once maximized if it was"""
        self._restore_geometry()
        self._restore_state()

    def _restore_geometry(self) -> None:
        """Gives the window its size and position remembered, before it's shown: when there are none, or the window
        is larger than its screen, it keeps the ones it was given"""
        if not self.enabled:
            return

        remembered = Geometry.from_tk(self._prefs.get(PrefEnum.WINDOW_GEOMETRY))
        if remembered is None:
            return

        try:
            screen = screen_of(self._window, remembered.x, remembered.y)
        except OSError as e:
            log(f"Screen of the window not found, placed as by default : {e}", logging.WARNING)
            return

        geometry = remembered.placed_on(screen)
        if geometry is None:
            return

        self._window.geometry(geometry.to_tk())
        self._normal_geometry = geometry.to_tk()  # until the window moves, e.g. opened maximized then closed

    def _restore_state(self) -> None:
        """Shows the window, at once maximized if it was when closed: it's never seen at its normal size first"""
        if self.enabled and self._prefs.get(PrefEnum.WINDOW_STATE) is WindowState.ZOOMED:
            zoom_window(self._window)
        else:
            self._window.deiconify()

    def _on_configure(self, event: tk.Event) -> None:
        if event.widget is not self._window:  # a Toplevel gets the <Configure> of each of its widgets too
            return

        if self._window.state() == WindowState.NORMAL.value and not is_window_zoomed(self._window):
            self._normal_geometry = self._window.geometry()


def screen_of(window: tk.Misc, x: int, y: int) -> Geometry:
    """Work area of the screen of the point x, y: on Windows the nearest screen plugged in, without its taskbar;
    elsewhere the screen Tk knows. Raises OSError when Windows can't tell it."""
    if sys.platform == "win32":
        return _screen_work_area(x, y)

    return Geometry(width=window.winfo_screenwidth(), height=window.winfo_screenheight(), x=0, y=0)


def _screen_work_area(x: int, y: int) -> Geometry:
    """Work area of the screen nearest to the point x, y, without its taskbar: Windows only, see screen_of()"""
    if sys.platform != "win32":
        raise OSError("Screens are only listed on Windows")

    import ctypes
    from ctypes import wintypes

    class MonitorInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    monitor_defaulttonearest = 2
    user32 = ctypes.windll.user32
    user32.MonitorFromPoint.restype = wintypes.HMONITOR
    user32.MonitorFromPoint.argtypes = (wintypes.POINT, wintypes.DWORD)
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MonitorInfo))

    monitor = user32.MonitorFromPoint(wintypes.POINT(x, y), monitor_defaulttonearest)
    info = MonitorInfo(cbSize=ctypes.sizeof(MonitorInfo))
    if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        raise ctypes.WinError()

    work = info.rcWork
    return Geometry(width=work.right - work.left, height=work.bottom - work.top, x=work.left, y=work.top)


def is_window_zoomed(window: tk.Tk | tk.Toplevel) -> bool:
    """Whether `window` is maximized"""
    if _windowing_system(window) == "x11":
        return window.tk.getboolean(window.attributes("-zoomed"))  # under X11 the state stays normal

    return window.state() == WindowState.ZOOMED.value


def zoom_window(window: tk.Tk | tk.Toplevel) -> None:
    """Maximizes `window`, showing it if it's hidden"""
    if _windowing_system(window) == "x11":
        window.attributes("-zoomed", True)  # under X11 the state stays normal
        window.deiconify()  # the attribute alone doesn't show the window
    else:
        window.state(WindowState.ZOOMED.value)  # shows the window too, never deiconify() after: it would unzoom it


def _windowing_system(window: tk.Misc) -> str:
    """Tk's windowing system for `window`: 'win32', 'x11' or 'aqua'"""
    return str(window.tk.call("tk", "windowingsystem"))
