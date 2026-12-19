"""
Tests for the updates of the client (Pytre_Client/app_updater.py) and for its update preferences in the about window
(Pytre_Client/app_about.py). The thread and the wait for its result run at once, the dialogs are faked: no window is
built, no request reaches GitHub.
"""

from datetime import date, timedelta
from pathlib import Path
from typing import cast
from unittest.mock import Mock, call, patch

import pytest

import Pytre_Client.app_updater as app_updater_module
from Pytre_Client.app_about import AboutWindow
from Pytre_Client.app_updater import BLOCKED_RETRY_DAYS, AppUpdater, cleanup_previous_update
from Pytre_Core.about import CLIENT_BASENAME, AppStage, AppVersion
from Pytre_Core.policy import UpdatePolicy
from Pytre_Core.updater import UpdateError, UpdateStartError
from Pytre_Core.user_prefs import PrefEnum

pytestmark = pytest.mark.unit

CURRENT_EXE = Path("C:/Apps/Pytre.exe")
NEW_EXE = Path("C:/Apps/Pytre.exe.new")
TODAY = date(2026, 12, 20)
RUNNING = AppVersion((2, 0, 0))


class _FixedDate(date):
    """Stands for datetime.date in app_updater.py: today is always TODAY"""

    @classmethod
    def today(cls):
        return TODAY


class _InlineThread:
    """Stands for threading.Thread: runs its target at once"""

    def __init__(self, target, daemon=False):
        self._target = target

    def start(self):
        self._target()


def _call_at_once(_parent, result_queue, callback):
    """Stands for tk_call_when_ready(): calls back with the result the thread put in the queue"""
    callback(*result_queue.get_nowait())


@pytest.fixture
def ui(monkeypatch) -> Mock:
    """The Tk parts AppUpdater uses: dialogs, overlay, browser. The thread and its result are run at once."""
    fakes = Mock()
    monkeypatch.setattr(app_updater_module, "Thread", _InlineThread)
    monkeypatch.setattr(app_updater_module, "tk_call_when_ready", _call_at_once)
    monkeypatch.setattr(app_updater_module, "messagebox", fakes.messagebox)
    monkeypatch.setattr(app_updater_module, "MsgDialog", fakes.dialog)
    monkeypatch.setattr(app_updater_module, "MsgOverlay", fakes.overlay)
    monkeypatch.setattr(app_updater_module, "webbrowser", fakes.browser)
    return fakes


@pytest.fixture
def today(monkeypatch) -> date:
    monkeypatch.setattr(app_updater_module, "date", _FixedDate)
    return TODAY


@pytest.fixture
def running(monkeypatch) -> AppVersion:
    """The version of the running app is always RUNNING"""
    monkeypatch.setattr(AppVersion, "current", classmethod(lambda _cls: RUNNING))
    return RUNNING


@pytest.fixture
def updater_cls(monkeypatch) -> Mock:
    """The Updater class as app_updater.py looks it up: its instance finds no update by default"""
    updater = Mock()
    updater.return_value.find_update.return_value = None
    updater.current_exe.return_value = CURRENT_EXE
    updater.can_replace_exe.return_value = True
    monkeypatch.setattr(app_updater_module, "Updater", updater)
    return updater


def _prefs(startup_check: bool = True, skipped: str = "", blocked: str = "", blocked_at: date | None = None) -> Mock:
    prefs = Mock()
    prefs.get.side_effect = lambda pref: {
        PrefEnum.UPDATE_CHECK: startup_check,
        PrefEnum.UPDATE_CHANNEL: AppStage.RELEASE,
        PrefEnum.UPDATE_SKIPPED: skipped,
        PrefEnum.UPDATE_BLOCKED: blocked,
        PrefEnum.UPDATE_BLOCKED_AT: blocked_at,
    }[pref]
    return prefs


def _app_updater(
    policy: UpdatePolicy = UpdatePolicy.ALLOWED, updatable: bool = True, busy: bool = False, **prefs
) -> AppUpdater:
    app_updater = AppUpdater(
        parent=Mock(),
        user_prefs=_prefs(**prefs),
        is_busy=Mock(return_value=busy),
        lock_ui=Mock(),
        unlock_ui=Mock(),
        restart=Mock(),
    )
    app_updater.updatable, app_updater.policy = updatable, policy
    return app_updater


def _release(version: str = "9.0.0") -> Mock:
    release = Mock(version=AppVersion.build_from_string(version), page_url="https://example.com/release", onedir=False)
    release.asset_size = 100
    release.download_update.return_value = NEW_EXE
    return release


# ================================================================================
# Whether to look for an update
# ================================================================================


@pytest.mark.parametrize(
    "policy, updatable, expected",
    [(UpdatePolicy.ALLOWED, True, True), (UpdatePolicy.ALLOWED, False, False), (UpdatePolicy.DISABLED, True, False)],
)
def test_can_update_needs_an_updatable_build_and_an_allowing_policy(policy, updatable, expected):
    assert _app_updater(policy, updatable=updatable).can_update is expected


@pytest.mark.parametrize(
    "policy, updatable, startup_check, expected",
    [
        (UpdatePolicy.ALLOWED, True, True, True),
        (UpdatePolicy.ALLOWED, True, False, False),
        (UpdatePolicy.ALLOWED, False, True, False),
        (UpdatePolicy.DISABLED, True, True, False),
    ],
)
def test_startup_check_needs_an_updatable_build_the_user_pref_and_an_allowing_policy(
    policy, updatable, startup_check, expected
):
    app_updater = _app_updater(policy, updatable=updatable, startup_check=startup_check)

    with patch.object(app_updater, "_check") as check:
        app_updater.check_at_startup()

    if expected:
        check.assert_called_once_with(manual=False)
    else:
        check.assert_not_called()


def test_a_manual_check_always_looks_and_reports_every_outcome():
    """Whatever the startup preference: the user asked for it"""
    app_updater = _app_updater(startup_check=False)

    with patch.object(app_updater, "_check") as check:
        app_updater.check_manually()

    check.assert_called_once_with(manual=True)


# ================================================================================
# Looking for an update
# ================================================================================


def _run_check(app_updater: AppUpdater, manual: bool) -> None:
    """The check the menu triggers, or the one at startup"""
    if manual:
        app_updater.check_manually()
    else:
        app_updater.check_at_startup()


@pytest.mark.parametrize("manual", [True, False])
def test_check_never_looks_for_a_release_when_disabled(ui, updater_cls, manual):
    """No Updater means no request to GitHub, whichever way the check was triggered"""
    _run_check(_app_updater(UpdatePolicy.DISABLED), manual)

    updater_cls.assert_not_called()
    ui.overlay.display.assert_not_called()


def test_check_looks_for_a_release_on_the_users_channel(ui, updater_cls):
    _app_updater().check_manually()

    updater_cls.assert_called_once_with(CLIENT_BASENAME, AppStage.RELEASE)
    updater_cls.return_value.find_update.assert_called_once()


@pytest.mark.parametrize("manual, expected_skipped", [(False, "8.0.0"), (True, None)])
def test_only_the_automatic_check_skips_the_version_the_user_ignored(ui, updater_cls, manual, expected_skipped):
    _run_check(_app_updater(skipped="8.0.0"), manual)

    [skipped] = updater_cls.return_value.find_update.call_args.args
    assert (str(skipped) if skipped else None) == expected_skipped


@pytest.mark.parametrize("manual, told", [(True, True), (False, False)])
def test_an_up_to_date_app_is_told_so_only_on_a_manual_check(ui, updater_cls, manual, told):
    _run_check(_app_updater(), manual)

    assert ui.messagebox.showinfo.called is told


@pytest.mark.parametrize("manual, told", [(True, True), (False, False)])
def test_a_failed_check_is_shown_only_on_a_manual_one(ui, updater_cls, manual, told):
    updater_cls.return_value.find_update.side_effect = UpdateError("GitHub unreachable")

    _run_check(_app_updater(), manual)

    assert ui.messagebox.showerror.called is told


def test_a_found_release_is_proposed(ui, updater_cls):
    release = _release()
    updater_cls.return_value.find_update.return_value = release
    app_updater = _app_updater()

    with patch.object(app_updater, "_propose") as propose:
        app_updater.check_at_startup()

    propose.assert_called_once_with(release)


@pytest.mark.parametrize(
    "manual, days_ago, proposed",
    [
        (False, 0, False),
        (False, BLOCKED_RETRY_DAYS - 1, False),
        (False, BLOCKED_RETRY_DAYS, True),
        (False, -1, True),
        (True, 0, True),
    ],
    ids=["blocked today", "retry day not reached", "retry day", "blocked in the future", "manual check"],
)
def test_a_version_that_failed_to_start_waits_before_the_automatic_check_proposes_it(
    ui, updater_cls, today, manual, days_ago, proposed
):
    """Windows may let it start once its file is known for long enough - the user can still ask for it at once"""
    release = _release("9.0.0")
    updater_cls.return_value.find_update.return_value = release
    app_updater = _app_updater(blocked="9.0.0", blocked_at=today - timedelta(days=days_ago))

    with patch.object(app_updater, "_propose") as propose:
        _run_check(app_updater, manual)

    assert propose.called is proposed
    ui.messagebox.showinfo.assert_not_called()  # not told it is up to date either


def test_a_version_newer_than_the_one_that_failed_to_start_is_proposed_at_once(ui, updater_cls, today):
    release = _release("9.0.1")
    updater_cls.return_value.find_update.return_value = release
    app_updater = _app_updater(blocked="9.0.0", blocked_at=today)

    with patch.object(app_updater, "_propose") as propose:
        app_updater.check_at_startup()

    propose.assert_called_once_with(release)


@pytest.mark.parametrize(
    "blocked, days_ago",
    [("2.0.0", 0), ("1.9.0", 0), ("2.0.1", BLOCKED_RETRY_DAYS), ("2.0.1", -1), ("", 0)],
    ids=["installed since", "older than the running one", "retry delay over", "blocked in the future", "day alone"],
)
def test_a_check_forgets_a_blocked_version_once_it_no_longer_matters(
    ui, updater_cls, today, running, blocked, days_ago
):
    app_updater = _app_updater(blocked=blocked, blocked_at=today - timedelta(days=days_ago))

    app_updater.check_manually()

    assert cast(Mock, app_updater._user_prefs).set.call_args_list == [
        call(PrefEnum.UPDATE_BLOCKED, "", save=False),
        call(PrefEnum.UPDATE_BLOCKED_AT, None),
    ]


@pytest.mark.parametrize(
    "blocked, blocked_at",
    [("2.0.1", TODAY), ("", None)],
    ids=["still blocked", "nothing blocked"],
)
def test_a_check_writes_no_pref_when_there_is_nothing_to_forget(ui, updater_cls, today, running, blocked, blocked_at):
    app_updater = _app_updater(blocked=blocked, blocked_at=blocked_at)

    app_updater.check_manually()

    cast(Mock, app_updater._user_prefs).set.assert_not_called()


def test_creating_the_updater_writes_no_pref(today, running):
    """A version no longer blocked is only forgotten by a check"""
    app_updater = _app_updater(blocked="1.9.0", blocked_at=TODAY)

    cast(Mock, app_updater._user_prefs).set.assert_not_called()


# ================================================================================
# Proposing it
# ================================================================================


def test_ignoring_a_release_remembers_its_version(ui, updater_cls):
    ui.dialog.ask.return_value = "Ignorer cette version"
    app_updater = _app_updater()

    app_updater._propose(_release("9.0.0"))

    cast(Mock, app_updater._user_prefs).set.assert_called_once_with(PrefEnum.UPDATE_SKIPPED, "9.0.0")


@pytest.mark.parametrize("answer, downloaded", [("Mettre à jour", True), ("Plus tard", False)])
def test_a_release_is_downloaded_only_when_the_user_asks(ui, updater_cls, answer, downloaded):
    ui.dialog.ask.return_value = answer
    app_updater = _app_updater()

    with patch.object(app_updater, "_download") as download:
        app_updater._propose(_release())

    assert download.called is downloaded


# ================================================================================
# Downloading it
# ================================================================================


def test_no_download_while_a_query_runs(ui, updater_cls):
    release = _release()

    _app_updater(busy=True)._download(release)

    ui.messagebox.showwarning.assert_called_once()
    release.download_update.assert_not_called()


@pytest.mark.parametrize("answer, opened", [("Oui", True), ("Non", False)])
def test_an_executable_that_cant_be_replaced_offers_the_release_page(ui, updater_cls, answer, opened):
    updater_cls.can_replace_exe.return_value = False
    ui.dialog.ask.return_value = answer
    release = _release()

    _app_updater()._download(release)

    release.download_update.assert_not_called()
    assert ui.browser.open_new_tab.called is opened


@pytest.mark.parametrize("answer, restarted", [("Oui", True), ("Non", False)])
def test_a_downloaded_executable_is_kept_for_the_closing_and_restarts_when_asked(ui, updater_cls, answer, restarted):
    ui.dialog.ask.return_value = answer
    app_updater = _app_updater()

    app_updater._download(_release())

    assert app_updater.pending == NEW_EXE
    assert app_updater.restart_after is restarted
    assert cast(Mock, app_updater._restart).called is restarted
    cast(Mock, app_updater._lock_ui).assert_called_once()
    ui.overlay.display.return_value.hide.assert_called_once_with(callback=app_updater._unlock_ui)


def test_a_release_downloaded_while_a_query_started_is_installed_at_the_closing(ui, updater_cls):
    """A query started during the download: no restart offered, it would stop the query"""
    app_updater = _app_updater()
    app_updater._is_busy = Mock(side_effect=[False, True])

    app_updater._download(_release())

    assert app_updater.pending == NEW_EXE
    assert app_updater.restart_after is False
    ui.messagebox.showinfo.assert_called_once()
    ui.dialog.ask.assert_not_called()


def test_a_failed_download_is_shown_and_keeps_nothing(ui, updater_cls):
    release = _release()
    release.download_update.side_effect = UpdateError("checksum mismatch")
    app_updater = _app_updater()

    app_updater._download(release)

    assert app_updater.pending is None
    ui.messagebox.showerror.assert_called_once()
    assert "Le téléchargement a échoué" in ui.messagebox.showerror.call_args.args[1]
    cast(Mock, app_updater._user_prefs).set.assert_not_called()  # not a version Windows refused
    ui.overlay.display.return_value.hide.assert_called_once_with(callback=app_updater._unlock_ui)


def test_a_new_version_that_does_not_start_is_told_apart_and_keeps_nothing(ui, updater_cls, today):
    """Downloaded but refused by Windows: the user is told the current version is kept, not that the download failed"""
    release = _release()
    release.download_update.side_effect = UpdateStartError("Pytre.exe.new couldn't be started: Access is denied")
    app_updater = _app_updater()

    app_updater._download(release)

    assert app_updater.pending is None
    msg = ui.messagebox.showerror.call_args.args[1]
    assert "sécurité Windows" in msg
    assert "Access is denied" in msg
    assert "téléchargement" not in msg
    ui.overlay.display.return_value.hide.assert_called_once_with(callback=app_updater._unlock_ui)


def test_a_new_version_that_does_not_start_is_remembered_with_the_day(ui, updater_cls, today):
    release = _release("9.0.0")
    release.download_update.side_effect = UpdateStartError("Pytre.exe.new couldn't be started: Access is denied")
    app_updater = _app_updater()

    app_updater._download(release)

    assert cast(Mock, app_updater._user_prefs).set.call_args_list == [
        call(PrefEnum.UPDATE_BLOCKED, "9.0.0", save=False),
        call(PrefEnum.UPDATE_BLOCKED_AT, today),
    ]


# ================================================================================
# Cleanup at startup
# ================================================================================


@pytest.mark.parametrize(
    "updatable, onedir, previous_deleted, folders_cleaned",
    [(False, True, True, False), (True, False, True, False), (True, True, False, False), (True, True, True, True)],
    ids=["not updatable", "single executable", "previous version still running", "onedir build"],
)
def test_cleanup_previous_update(updater_cls, updatable, onedir, previous_deleted, folders_cleaned):
    updater_cls.is_updatable.return_value = updatable
    updater_cls.is_onedir.return_value = onedir
    updater_cls.cleanup_previous.return_value = previous_deleted

    cleanup_previous_update()

    assert updater_cls.cleanup_previous.called is updatable
    assert updater_cls.cleanup_contents_folders.called is folders_cleaned


# ================================================================================
# About window preferences
# ================================================================================


def fake_about(policy: UpdatePolicy, check: bool = True, channel: str = "RELEASE") -> Mock:
    """AboutWindow whose user kept the startup check on and the RELEASE channel, then selected `check`/`channel`"""
    about = Mock()
    about.update_policy = policy
    about.update_check = True
    about.update_channel = AppStage.RELEASE
    about.upd_checkbox_var.get.return_value = check
    about.upd_combo.get.return_value = channel
    return about


def test_about_saves_nothing_when_updates_are_disabled():
    about = fake_about(UpdatePolicy.DISABLED, check=False, channel="BETA")

    AboutWindow.save_channel(about)

    about.user_prefs.set.assert_not_called()
    about.user_prefs.save.assert_not_called()


def test_about_saves_the_startup_check_and_channel_when_allowed():
    about = fake_about(UpdatePolicy.ALLOWED, check=False, channel="BETA")

    AboutWindow.save_channel(about)

    about.user_prefs.set.assert_any_call(PrefEnum.UPDATE_CHECK, False, save=False)
    about.user_prefs.set.assert_any_call(PrefEnum.UPDATE_CHANNEL, AppStage.BETA, save=False)
    about.user_prefs.save.assert_called_once()


def test_about_saves_nothing_when_closed_without_ok():
    about = fake_about(UpdatePolicy.ALLOWED, check=False)
    about.updatable = True
    about.parent = None

    AboutWindow.app_exit(about, save_prefs=False)

    about.save_channel.assert_not_called()
