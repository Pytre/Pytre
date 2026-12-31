"""User interface for updates: looking for a newer release, downloading it while the app runs, then installing it
once the UI loop has ended as the running executable can only be renamed"""

import logging
import tkinter as tk
import webbrowser
from collections.abc import Callable
from datetime import date
from pathlib import Path
from queue import Queue as ThreadQueue
from threading import Thread
from tkinter import messagebox

from Pytre_Client.MsgDialog import MsgDialog
from Pytre_Client.MsgOverlay import MsgOverlay
from Pytre_Client.ui_utils import show_msg_alone
from Pytre_Client.ui_utils_thread import tk_call_when_ready
from Pytre_Core import utils
from Pytre_Core.about import CLIENT_BASENAME, AppVersion, full_version
from Pytre_Core.i18n import _, translated_msg
from Pytre_Core.policy import UpdatePolicy
from Pytre_Core.system_errors import file_error
from Pytre_Core.updater import Release, UpdateError, Updater, UpdateStartError
from Pytre_Core.user_prefs import PrefEnum, UserPrefs

BLOCKED_RETRY_DAYS: int = 3  # days before the automatic check proposes again a version that failed to start


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    utils.log(msg, level=level, sublogger=sublogger)


class AppUpdater:
    """User interface of Pytre_Core.updater.Updater: looks for a newer release, proposes it and downloads it while
    the app runs. The downloaded executable is installed once the UI loop has ended, see install_update()."""

    def __init__(
        self,
        parent: tk.Toplevel,
        user_prefs: UserPrefs,
        is_busy: Callable[[], bool],
        lock_ui: Callable[[], None],
        unlock_ui: Callable[[], None],
        restart: Callable[[], None],
    ) -> None:
        """`parent` the window the dialogs are shown over,
        `user_prefs` the user's update preferences: startup check, channel, version ignored,
        `is_busy` tells whether a query is running,
        `lock_ui` / `unlock_ui` frame a download,
        `restart` ends the app: the downloaded executable is then installed and started."""

        self._parent: tk.Toplevel = parent
        self._user_prefs: UserPrefs = user_prefs
        self._is_busy: Callable[[], bool] = is_busy
        self._lock_ui: Callable[[], None] = lock_ui
        self._unlock_ui: Callable[[], None] = unlock_ui
        self._restart: Callable[[], None] = restart

        self.updatable: bool = Updater.is_updatable()
        self.policy: UpdatePolicy = UpdatePolicy.load() if self.updatable else UpdatePolicy.ALLOWED
        self.pending: Path | None = None  # downloaded executable, installed once the UI loop has ended
        self.restart_after: bool = False

    @property
    def can_update(self) -> bool:
        """Whether the user can look for an update: an updatable build whose policy allows it"""

        return self.updatable and self.policy is UpdatePolicy.ALLOWED

    def check_at_startup(self):
        """Looks for a newer release if the user's preference and the policy allow it: only a release found is
        told, the version the user chose to ignore being skipped"""
        if self.can_update and self._user_prefs.get(PrefEnum.UPDATE_CHECK):
            self._check(manual=False)

    def check_manually(self):
        """Looks for a newer release, reporting every outcome: none found, failed check"""
        self._check(manual=True)

    def _check(self, manual: bool = False):
        """Looks for a newer release in a background thread. The automatic check stays silent unless an
        update is found and skips the version the user chose to ignore - the manual one reports every outcome."""
        if self.policy is UpdatePolicy.DISABLED:
            return

        user_prefs = self._user_prefs

        updater = Updater(CLIENT_BASENAME, user_prefs.get(PrefEnum.UPDATE_CHANNEL))

        skipped_txt: str = user_prefs.get(PrefEnum.UPDATE_SKIPPED)
        skipped = AppVersion.build_from_string(skipped_txt) if skipped_txt and not manual else None

        overlay = MsgOverlay.display(self._parent, _("Checking for updates..."), 500) if manual else None

        def worker():
            try:
                update = updater.find_update(skipped)
                result_queue.put((update, None))
            except UpdateError as e:
                result_queue.put((None, e))

        def check_end(release: Release | None, error: UpdateError | None):
            if overlay:
                overlay.hide()

            blocked = self._blocked_version()  # also forgets it from UserPrefs once it no longer matters

            if error:
                log(f"Update check failed: {error}", logging.WARNING)
                if manual:
                    msg = _("Unable to check for updates:\n{error}").format(error=translated_msg(error))
                    messagebox.showerror(_("Update"), msg, parent=self._parent)
            elif release and not manual and blocked == str(release.version):
                log(
                    f"Update {release.version} not proposed: "
                    f"it failed to start less than {BLOCKED_RETRY_DAYS} days ago"
                )
            elif release:
                self._propose(release)
            elif manual:
                msg = _("You already use the latest version available ({version}).").format(version=full_version())
                messagebox.showinfo(_("Update"), msg, parent=self._parent)

        result_queue: ThreadQueue[tuple[Release | None, UpdateError | None]] = ThreadQueue()
        Thread(target=worker, daemon=True).start()
        tk_call_when_ready(self._parent, result_queue, check_end)

    def _blocked_version(self) -> str:
        """Version that failed to start on this computer less than BLOCKED_RETRY_DAYS ago, still newer than the
        running one - Windows may let it start once its file is known for long enough. Otherwise forgets it, as it
        no longer matters, and returns an empty string."""
        blocked: str = self._user_prefs.get(PrefEnum.UPDATE_BLOCKED)
        blocked_at: date | None = self._user_prefs.get(PrefEnum.UPDATE_BLOCKED_AT)

        if not blocked and blocked_at is None:
            return ""

        newer = blocked and AppVersion.build_from_string(blocked) > AppVersion.current()
        if newer and blocked_at is not None and 0 <= (date.today() - blocked_at).days < BLOCKED_RETRY_DAYS:
            return blocked

        self._user_prefs.set(PrefEnum.UPDATE_BLOCKED, "", save=False)
        self._user_prefs.set(PrefEnum.UPDATE_BLOCKED_AT, None)

        return ""

    def _propose(self, release: Release):
        update_txt, later_txt, skip_txt = _("Update now"), _("Later"), _("Skip this version")
        answer = MsgDialog.ask(
            _("Update"),
            _("Version {version} available.\nVersion used: {current}").format(
                version=release.version, current=full_version()
            ),
            buttons_txt=(update_txt, later_txt, skip_txt),
            parent=self._parent,
        )
        if answer == skip_txt:
            self._user_prefs.set(PrefEnum.UPDATE_SKIPPED, str(release.version))
        elif answer == update_txt:
            self._download(release)

    def _download(self, release: Release):
        if self._is_busy():
            msg = _("A query is running, start the update again once it has ended.")
            messagebox.showwarning(_("Update"), msg, parent=self._parent)
            return

        # if update can be done automatically, do it and return
        current_exe = Updater.current_exe()
        if Updater.can_replace_exe(current_exe):
            self._download_now(release, current_exe)
            return

        # if update can't be done automatically propose to open release webpage
        msg = _(
            "{exe} can't be replaced in its folder.\nOpen the download page to install the update by hand?"
        ).format(exe=current_exe.name)
        yes_txt, no_txt = _("Yes"), _("No")
        answer = MsgDialog.ask(_("Update"), msg, buttons_txt=(yes_txt, no_txt), parent=self._parent)
        if answer == yes_txt:
            webbrowser.open_new_tab(release.page_url)

    def _download_now(self, release: Release, current_exe: Path):
        title = _("Downloading the version {version}...").format(version=release.version)
        overlay = MsgOverlay.display(self._parent, title)
        self._lock_ui()
        progress = {"received": 0, "done": False}

        def on_progress(received: int, _total: int):
            progress["received"] = received  # worker thread: no Tk call here, show_progress() displays it

        def show_progress():
            if progress["done"]:
                return

            if progress["received"] >= release.asset_size:
                overlay.update_msg(_("Installing the version {version}...").format(version=release.version))
            else:
                percent = progress["received"] * 100 // max(release.asset_size, 1)
                overlay.update_msg(_("{title} {percent}%").format(title=title, percent=percent))

            self._parent.after(250, show_progress)

        def worker():
            try:
                dl_file: Path = release.download_update(current_exe, on_progress=on_progress)
                result_queue.put((dl_file, None))
            except UpdateError as e:
                result_queue.put((None, e))

        def download_end(new_exe: Path | None, error: UpdateError | None):
            progress["done"] = True
            overlay.hide(callback=self._unlock_ui)

            if error is not None:
                log(f"Update failed: {error}", logging.ERROR)
                if isinstance(error, UpdateStartError):
                    self._user_prefs.set(PrefEnum.UPDATE_BLOCKED, str(release.version), save=False)
                    self._user_prefs.set(PrefEnum.UPDATE_BLOCKED_AT, date.today())
                    msg = _(
                        "The version {version} fails to start on this computer, the Windows security has probably"
                        " blocked it. The current version is kept.\n\nDetail: {error}"
                    ).format(version=release.version, error=translated_msg(error))
                else:
                    msg = _("The download failed:\n{error}").format(error=translated_msg(error))
                messagebox.showerror(_("Update"), msg, parent=self._parent)
                return

            self.pending = new_exe
            if self._is_busy():
                msg = _("The version {version} is ready, it will be installed when the application closes.")
                messagebox.showinfo(_("Update"), msg.format(version=release.version), parent=self._parent)
                return

            msg = _(
                "The version {version} is ready.\nRestart now to install it?\n\n(otherwise, it will be installed when"
                " the application closes)"
            ).format(version=release.version)
            yes_txt, no_txt = _("Yes"), _("No")
            if MsgDialog.ask(_("Update"), msg, buttons_txt=(yes_txt, no_txt), parent=self._parent) == yes_txt:
                self.restart_after = True
                self._restart()

        result_queue: ThreadQueue[tuple[Path | None, UpdateError | None]] = ThreadQueue()
        Thread(target=worker, daemon=True).start()
        tk_call_when_ready(self._parent, result_queue, download_end)
        show_progress()


def cleanup_previous_update() -> None:
    """At startup, deletes what the previous update left: the replaced executable, and for a onedir build the
    contents folders of the previous versions"""
    if not Updater.is_updatable():
        return

    current_exe = Updater.current_exe()
    if Updater.cleanup_previous(current_exe) and Updater.is_onedir():
        Updater.cleanup_contents_folders(current_exe, AppVersion.current())


def install_update(new_exe: Path, restart: bool):
    """Swaps in the downloaded executable once the UI loop has ended - the running one can only be renamed,
    and no new execution process must start from the swapped path - then starts it if asked"""
    current_exe = Updater.current_exe()
    try:
        Updater.install(current_exe, new_exe)
    except UpdateError as e:
        log(f"Update install failed: {e}", logging.ERROR)
        show_msg_alone(_("The update couldn't be installed:\n{error}").format(error=translated_msg(e)))
        return

    if restart:
        try:
            Updater.restart(current_exe)
        except OSError as e:
            log(f"Restart after update failed: {e}", logging.ERROR)
            msg = _("The update has been installed but the restart failed:\n{error}")
            show_msg_alone(msg.format(error=translated_msg(file_error(e))))
