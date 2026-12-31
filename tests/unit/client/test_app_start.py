"""
Tests for Pytre_Client/app.py app_start() and Pytre_Client/app_updater.py install_update() - App and Updater are
replaced by mocks, so these tests never start a UI nor touch a real executable
"""

import sys
from pathlib import Path
from tkinter import messagebox
from unittest.mock import MagicMock, Mock, patch

import pytest

from Pytre_Client.app import App, app_start, start_new_instance  # the real ones, before the fixtures patch them
from Pytre_Client.app_updater import install_update
from Pytre_Core import i18n
from Pytre_Core.about import AppVersion
from Pytre_Core.app_folders import UserFolderError
from Pytre_Core.context import AppMode
from Pytre_Core.i18n import Language
from Pytre_Core.updater import UpdateError

CURRENT_EXE = Path("C:/Apps/Pytre.exe")
NEW_EXE = Path("C:/Apps/Pytre.exe.new")


@pytest.fixture(autouse=True)
def mock_updater():
    """Never let app_start() rename or restart the real sys.executable - not an official build by default.
    The same mock where app.py and app_updater.py look the Updater up."""
    with patch("Pytre_Client.app.Updater") as updater, patch("Pytre_Client.app_updater.Updater", new=updater):
        updater.is_updatable.return_value = False
        updater.is_onedir.return_value = False
        updater.cleanup_previous.return_value = True
        updater.current_exe.return_value = CURRENT_EXE
        yield updater


@pytest.fixture(autouse=True)
def mock_prepare_user_folders():
    """Never let app_start() move or create user folders - tested on their own in test_app_folders.py"""
    with patch("Pytre_Client.app.prepare_user_folders") as prepare:
        yield prepare


@pytest.fixture(autouse=True)
def app_without_pending_update():
    """App mock whose UI loop ends without any downloaded update - a bare Mock attribute would be truthy"""
    with patch("Pytre_Client.app.App") as mock_app:
        mock_app.return_value.app_updater.pending = None
        mock_app.return_value.app_updater.restart_after = False
        mock_app.return_value.restart_after_exit = False
        yield mock_app


@pytest.fixture(autouse=True)
def mock_start_new_instance():
    """Never let app_start() start the real client again - a bare Mock attribute of an App patched by a test would
    ask for a restart"""
    with patch("Pytre_Client.app.start_new_instance") as start:
        yield start


@pytest.fixture(autouse=True)
def restore_active_language(monkeypatch):
    """app_start() activates a language: each test gets back the one it started with"""
    monkeypatch.setattr(i18n, "_translator", i18n._translator)
    monkeypatch.setattr(i18n, "_active", i18n._active)


@pytest.fixture(autouse=True)
def english_system(monkeypatch):
    """The system's language app_start() activates first is English, whatever the machine running the tests"""
    monkeypatch.setattr(Language, "from_system", classmethod(lambda _cls: Language.EN))


@pytest.mark.unit
@pytest.mark.parametrize("detected_mode", [AppMode.HYBRID, AppMode.CLIENT])
def test_app_start_without_mode_uses_detected_mode(detected_mode):
    with (
        patch("Pytre_Client.app.App") as MockApp,
        patch("Pytre_Client.app.detect_client_mode", return_value=detected_mode) as mock_detect,
        patch("Pytre_Client.app.secret_key_available", return_value=True),
    ):
        app_start()

    mock_detect.assert_called_once_with()
    MockApp.assert_called_once_with(detected_mode)
    MockApp.return_value.mainloop.assert_called_once()


@pytest.mark.unit
def test_app_start_with_explicit_mode_skips_detection():
    """--init-hybrid: HYBRID is forced even if the settings database doesn't exist yet"""
    with (
        patch("Pytre_Client.app.App") as MockApp,
        patch("Pytre_Client.app.detect_client_mode") as mock_detect,
        patch("Pytre_Client.app.secret_key_available", return_value=True),
    ):
        app_start(AppMode.HYBRID)

    mock_detect.assert_not_called()
    MockApp.assert_called_once_with(AppMode.HYBRID)


@pytest.mark.unit
def test_app_start_swallows_system_exit():
    """App exits through SystemExit (access refused, outdated version...) - app_start must end quietly"""
    with (
        patch("Pytre_Client.app.App", Mock(side_effect=SystemExit)),
        patch("Pytre_Client.app.detect_client_mode", return_value=AppMode.CLIENT),
    ):
        app_start()


@pytest.mark.unit
@pytest.mark.parametrize("mode", [None, AppMode.HYBRID])
def test_app_start_in_hybrid_mode_without_secret_key_shows_a_message_instead_of_starting(mode):
    """Build without credentials_secrets.py: an explanation instead of a traceback, App never starts"""
    with (
        patch("Pytre_Client.app.App") as MockApp,
        patch("Pytre_Client.app.detect_client_mode", return_value=AppMode.HYBRID),
        patch("Pytre_Client.app.secret_key_available", return_value=False),
        patch("Pytre_Client.app.show_msg_alone") as mock_show,
    ):
        app_start(mode)

    mock_show.assert_called_once()
    assert "hybrid mode" in mock_show.call_args.args[0]
    MockApp.assert_not_called()


@pytest.mark.unit
def test_app_start_in_client_mode_does_not_need_the_secret_key():
    with (
        patch("Pytre_Client.app.App") as MockApp,
        patch("Pytre_Client.app.detect_client_mode", return_value=AppMode.CLIENT),
        patch("Pytre_Client.app.secret_key_available", return_value=False),
        patch("Pytre_Client.app.show_msg_alone") as mock_show,
    ):
        app_start()

    mock_show.assert_not_called()
    MockApp.assert_called_once_with(AppMode.CLIENT)


# ================================================================================
# Self-update
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize("updatable, cleaned", [(True, True), (False, False)])
def test_app_start_deletes_the_previous_executable_of_an_official_build(mock_updater, updatable, cleaned):
    mock_updater.is_updatable.return_value = updatable
    with patch("Pytre_Client.app.detect_client_mode", return_value=AppMode.CLIENT):
        app_start()

    if cleaned:
        mock_updater.cleanup_previous.assert_called_once_with(CURRENT_EXE)
    else:
        mock_updater.cleanup_previous.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize(
    "onedir, previous_deleted, cleaned",
    [(True, True, True), (True, False, False), (False, True, False)],
    ids=["onedir build", "previous version still running", "single executable"],
)
def test_app_start_deletes_the_older_contents_folders_of_a_onedir_build(
    mock_updater, onedir, previous_deleted, cleaned
):
    """Only once the previous executable is deleted: no window of an older version can still use its folder"""
    mock_updater.is_updatable.return_value = True
    mock_updater.is_onedir.return_value = onedir
    mock_updater.cleanup_previous.return_value = previous_deleted

    with patch("Pytre_Client.app.detect_client_mode", return_value=AppMode.CLIENT):
        app_start()

    if cleaned:
        mock_updater.cleanup_contents_folders.assert_called_once_with(CURRENT_EXE, AppVersion.current())
    else:
        mock_updater.cleanup_contents_folders.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize("restart", [True, False])
def test_app_start_installs_the_pending_update_once_the_ui_loop_has_ended(
    mock_updater, app_without_pending_update, restart
):
    mock_updater.is_updatable.return_value = True
    my_app = app_without_pending_update.return_value
    my_app.app_updater.pending = NEW_EXE
    my_app.app_updater.restart_after = restart
    calls = MagicMock()
    my_app.mainloop.side_effect = lambda: calls.mainloop()
    mock_updater.install.side_effect = lambda current, new: calls.install(current, new)

    with patch("Pytre_Client.app.detect_client_mode", return_value=AppMode.CLIENT):
        app_start()

    assert [call[0] for call in calls.mock_calls] == ["mainloop", "install"]
    mock_updater.install.assert_called_once_with(CURRENT_EXE, NEW_EXE)
    if restart:
        mock_updater.restart.assert_called_once_with(CURRENT_EXE)
    else:
        mock_updater.restart.assert_not_called()


@pytest.mark.unit
def test_app_start_without_pending_update_installs_nothing(mock_updater):
    mock_updater.is_updatable.return_value = True
    with patch("Pytre_Client.app.detect_client_mode", return_value=AppMode.CLIENT):
        app_start()

    mock_updater.install.assert_not_called()
    mock_updater.restart.assert_not_called()


@pytest.mark.unit
def test_app_start_never_installs_outside_an_official_build(mock_updater, app_without_pending_update):
    """Run from sources or a build with the key: the running executable is the Python interpreter or an
    administrator-managed build, it must never be renamed even if a pending update is somehow set"""
    my_app = app_without_pending_update.return_value
    my_app.app_updater.pending = NEW_EXE
    my_app.app_updater.restart_after = True

    with patch("Pytre_Client.app.detect_client_mode", return_value=AppMode.CLIENT):
        app_start()

    mock_updater.install.assert_not_called()
    mock_updater.restart.assert_not_called()


@pytest.mark.unit
def test_app_start_exiting_during_init_installs_nothing(mock_updater, app_without_pending_update):
    mock_updater.is_updatable.return_value = True
    app_without_pending_update.side_effect = SystemExit
    with patch("Pytre_Client.app.detect_client_mode", return_value=AppMode.CLIENT):
        app_start()

    mock_updater.install.assert_not_called()


@pytest.mark.unit
def test_install_update_swaps_and_restarts(mock_updater):
    install_update(NEW_EXE, restart=True)

    mock_updater.install.assert_called_once_with(CURRENT_EXE, NEW_EXE)
    mock_updater.restart.assert_called_once_with(CURRENT_EXE)


@pytest.mark.unit
def test_install_update_failure_shows_an_error_and_does_not_restart(mock_updater):
    mock_updater.install.side_effect = UpdateError("Pytre.exe is locked")

    with patch("Pytre_Client.app_updater.show_msg_alone") as mock_show:
        install_update(NEW_EXE, restart=True)

    mock_updater.restart.assert_not_called()
    mock_show.assert_called_once()
    assert "Pytre.exe is locked" in mock_show.call_args.args[0]


@pytest.mark.unit
def test_install_update_failing_to_restart_shows_an_error(mock_updater):
    """The new version is installed: only its start failed, such as when Windows refuses it"""
    mock_updater.restart.side_effect = PermissionError("Access is denied")

    with patch("Pytre_Client.app_updater.show_msg_alone") as mock_show:
        install_update(NEW_EXE, restart=True)  # must not raise

    mock_updater.install.assert_called_once_with(CURRENT_EXE, NEW_EXE)
    mock_show.assert_called_once()
    assert "access denied" in mock_show.call_args.args[0]  # the app's own text, not the system's


@pytest.mark.unit
def test_app_start_prepares_user_folders_before_opening_the_app(mock_prepare_user_folders, app_without_pending_update):
    """The user's files must be in their folder before App opens any of them"""
    app_created_before: list[bool] = []
    mock_prepare_user_folders.side_effect = lambda: app_created_before.append(app_without_pending_update.called)

    with patch("Pytre_Client.app.detect_client_mode", return_value=AppMode.CLIENT):
        app_start()

    assert app_created_before == [False]
    app_without_pending_update.assert_called_once()


@pytest.mark.unit
def test_app_start_warns_and_starts_anyway_when_user_folders_cant_be_prepared(
    mock_prepare_user_folders, app_without_pending_update
):
    """The user's files stay in the former folder for the session: nothing blocks the client"""
    error = UserFolderError("Couldn't move ~/Pytre: file in use")
    mock_prepare_user_folders.side_effect = error

    with (
        patch("Pytre_Client.app.show_msg_alone") as show_message,
        patch("Pytre_Client.app.detect_client_mode", return_value=AppMode.CLIENT),
    ):
        app_start()

    show_message.assert_called_once()
    msg, show = show_message.call_args.args
    assert str(error) in msg
    assert show is messagebox.showwarning  # a warning: the client starts anyway
    app_without_pending_update.assert_called_once_with(AppMode.CLIENT)


# ================================================================================
# app_start - language
# ================================================================================


@pytest.mark.unit
def test_app_start_activates_the_system_language_then_the_saved_one_before_opening_the_app(
    mock_prepare_user_folders, app_without_pending_update
):
    """The system's one for a message about the user's folders, read before them; the saved one once they're
    ready, before the app loads its preferences, so they take the defaults of this language"""
    calls = Mock()
    calls.attach_mock(mock_prepare_user_folders, "prepare_user_folders")
    calls.attach_mock(app_without_pending_update, "app")

    with (
        patch("Pytre_Core.i18n.activate_language", calls.activate_language),
        patch("Pytre_Client.app.UserPrefs.get_language_from_file", return_value=Language.FR),
        patch("Pytre_Client.app.detect_client_mode", return_value=AppMode.CLIENT),
    ):
        app_start()

    called = [(name, args) for name, args, _kwargs in calls.mock_calls if "." not in name]
    assert called[:4] == [
        ("activate_language", (Language.SYSTEM,)),
        ("prepare_user_folders", ()),
        ("activate_language", (Language.FR,)),
        ("app", (AppMode.CLIENT,)),
    ]


# ================================================================================
# app_start - restart
# ================================================================================


@pytest.mark.unit
def test_app_start_starts_the_client_again_once_asked_by_the_app(app_without_pending_update, mock_start_new_instance):
    app_without_pending_update.return_value.restart_after_exit = True

    with patch("Pytre_Client.app.detect_client_mode", return_value=AppMode.CLIENT):
        app_start()

    mock_start_new_instance.assert_called_once_with()


@pytest.mark.unit
def test_app_start_without_a_restart_asked_starts_nothing(mock_start_new_instance):
    with patch("Pytre_Client.app.detect_client_mode", return_value=AppMode.CLIENT):
        app_start()

    mock_start_new_instance.assert_not_called()


@pytest.mark.unit
def test_app_start_restart_with_a_pending_update_starts_the_new_version(
    mock_updater, app_without_pending_update, mock_start_new_instance
):
    """The update installed restarts the client itself: not a second start of the former version"""
    mock_updater.is_updatable.return_value = True
    app_without_pending_update.return_value.app_updater.pending = NEW_EXE
    app_without_pending_update.return_value.restart_after_exit = True

    with (
        patch("Pytre_Client.app.install_update") as mock_install,
        patch("Pytre_Client.app.detect_client_mode", return_value=AppMode.CLIENT),
    ):
        app_start()

    mock_install.assert_called_once_with(NEW_EXE, True)
    mock_start_new_instance.assert_not_called()


# ================================================================================
# start_new_instance
# ================================================================================


@pytest.mark.unit
def test_start_new_instance_of_a_build_starts_its_executable(mock_updater, monkeypatch):
    monkeypatch.setattr("sys.frozen", True, raising=False)

    with patch("Pytre_Client.app.subprocess.Popen") as mock_popen:
        start_new_instance()

    mock_updater.restart.assert_called_once_with(CURRENT_EXE)
    mock_popen.assert_not_called()


@pytest.mark.unit
def test_start_new_instance_from_the_sources_runs_the_package(mock_updater, monkeypatch):
    monkeypatch.delattr("sys.frozen", raising=False)

    with patch("Pytre_Client.app.subprocess.Popen") as mock_popen:
        start_new_instance()

    mock_popen.assert_called_once()
    assert mock_popen.call_args.args[0] == [sys.executable, "-m", "Pytre_Client"]
    mock_updater.restart.assert_not_called()


@pytest.mark.unit
def test_start_new_instance_failing_tells_it(monkeypatch):
    """Once the window is gone: the user starts the client again"""
    monkeypatch.delattr("sys.frozen", raising=False)

    with (
        patch("Pytre_Client.app.subprocess.Popen", side_effect=PermissionError("Access is denied")),
        patch("Pytre_Client.app.show_msg_alone") as mock_show,
    ):
        start_new_instance()  # must not raise

    mock_show.assert_called_once()
    assert "access denied" in mock_show.call_args.args[0]  # the app's own text, not the system's


# ================================================================================
# App.restart
# ================================================================================


@pytest.mark.unit
def test_app_restart_ends_the_app_to_start_it_again():
    app = Mock(restart_after_exit=False)
    app.query_exec.is_running = False

    App.restart(app)

    assert app.restart_after_exit is True
    app.app_exit.assert_called_once_with()


@pytest.mark.unit
def test_app_restart_during_an_execution_only_tells_the_language_applies_at_the_next_start():
    """A restart would stop the execution running"""
    app = Mock(restart_after_exit=False)
    app.query_exec.is_running = True

    with patch("Pytre_Client.app.messagebox.showinfo") as mock_info:
        App.restart(app)

    mock_info.assert_called_once()
    assert app.restart_after_exit is False
    app.app_exit.assert_not_called()
