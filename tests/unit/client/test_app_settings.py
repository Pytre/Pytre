"""
Tests for Pytre_Client/app_settings.py: the list of the user preferences window and the restart proposed when the
language changes. Against a real (hidden) Tk window, since a display is available.
"""

from tkinter import ttk
from unittest.mock import Mock, patch

import pytest

from Pytre_Client.app_settings import UserPrefsWindow
from Pytre_Core import i18n
from Pytre_Core.i18n import Language
from Pytre_Core.user_prefs import PrefEnum, UserPrefs

pytestmark = pytest.mark.unit

LANGUAGE_KEY = PrefEnum.LANGUAGE.json_name


@pytest.fixture(autouse=True)
def english_active(monkeypatch):
    """English as the active language, as before any activation: whatever a former test activated"""
    monkeypatch.setattr(i18n, "_active", Language.EN)


@pytest.fixture
def prefs() -> UserPrefs:
    """The user's preferences, in the folders isolated for every unit test"""
    return UserPrefs()


@pytest.fixture
def open_window(root, prefs):
    """Opens the user preferences window over the hidden test window, `on_restart` given or not"""
    windows: list[UserPrefsWindow] = []

    def open_it(on_restart=None) -> UserPrefsWindow:
        window = UserPrefsWindow(prefs, parent=root, on_restart=on_restart)
        window.withdraw()
        windows.append(window)
        return window

    yield open_it

    for window in windows:
        if window.winfo_exists():
            window.destroy()


def language_combobox(window: UserPrefsWindow) -> ttk.Combobox:
    combobox = window.entries[LANGUAGE_KEY].w_entry
    assert isinstance(combobox, ttk.Combobox)
    return combobox


def choose_language(window: UserPrefsWindow, language: Language) -> None:
    window.entries[LANGUAGE_KEY].set_value(language.value)


# ================================================================================
# The list of the languages
# ================================================================================


def test_languages_are_listed_system_first_then_in_alphabetical_order(open_window):
    window = open_window()

    labels = list(language_combobox(window).cget("values"))

    assert labels[0] == f"Système ({Language.SYSTEM.effective().native_name})"
    assert labels[1:] == sorted(labels[1:], key=str.casefold)
    assert set(labels[1:]) == {language.native_name for language in Language if language is not Language.SYSTEM}


def test_language_list_cannot_be_typed_in(open_window):
    assert str(language_combobox(open_window()).cget("state")) == "readonly"


@pytest.mark.parametrize("language", list(Language))
def test_the_saved_language_is_selected(open_window, prefs, language):
    prefs.set(PrefEnum.LANGUAGE, language, save=False)

    window = open_window()

    assert window.entries[LANGUAGE_KEY].get_value() == language.value


def test_a_value_out_of_the_choices_selects_the_first_one_the_default(open_window):
    window = open_window()
    entry = window.entries[LANGUAGE_KEY]

    entry.set_value("not a language")

    assert language_combobox(window).current() == 0
    assert entry.get_value() == Language.SYSTEM.value


def test_get_value_is_the_value_at_the_position_selected_not_its_label(open_window):
    """Two languages could show the same label: the value is found back by its position"""
    window = open_window()
    combobox = language_combobox(window)

    combobox.current(list(window.entries[LANGUAGE_KEY].choices).index(Language.FR.value))

    assert window.entries[LANGUAGE_KEY].get_value() == Language.FR.value


def test_the_other_entries_keep_their_text(open_window):
    entry = open_window().entries[PrefEnum.CSV_DELIMITER.json_name]

    entry.set_value("|")

    assert entry.get_value() == "|"


# ================================================================================
# Saving: the restart proposed
# ================================================================================


def test_a_language_chosen_is_saved_and_a_restart_proposed(open_window):
    on_restart = Mock()
    window = open_window(on_restart)
    choose_language(window, Language.FR)

    with patch("Pytre_Client.app_settings.messagebox.askyesno", return_value=True) as mock_ask:
        window.settings_save()

    assert UserPrefs().get(PrefEnum.LANGUAGE) is Language.FR  # saved in the file
    mock_ask.assert_called_once()
    assert mock_ask.call_args.kwargs["parent"] is window  # asked over the window, before it closes
    on_restart.assert_called_once_with()
    assert not window.winfo_exists()


def test_a_restart_refused_leaves_the_language_for_the_next_start(open_window):
    on_restart = Mock()
    window = open_window(on_restart)
    choose_language(window, Language.FR)

    with patch("Pytre_Client.app_settings.messagebox.askyesno", return_value=False):
        window.settings_save()

    assert UserPrefs().get(PrefEnum.LANGUAGE) is Language.FR
    on_restart.assert_not_called()


def test_no_restart_proposed_when_the_language_is_not_changed(open_window):
    """Saving other preferences, after a restart refused once, doesn't ask again"""
    on_restart = Mock()
    window = open_window(on_restart)
    window.entries[PrefEnum.CSV_DELIMITER.json_name].set_value("|")

    with patch("Pytre_Client.app_settings.messagebox.askyesno") as mock_ask:
        window.settings_save()

    mock_ask.assert_not_called()
    on_restart.assert_not_called()


def test_no_restart_proposed_when_the_language_chosen_is_the_active_one(open_window, prefs):
    """French saved but English still active, the restart refused: choosing English back needs no restart"""
    prefs.set(PrefEnum.LANGUAGE, Language.FR, save=False)
    on_restart = Mock()
    window = open_window(on_restart)
    choose_language(window, Language.EN)

    with patch("Pytre_Client.app_settings.messagebox.askyesno") as mock_ask:
        window.settings_save()

    mock_ask.assert_not_called()
    on_restart.assert_not_called()


def test_no_restart_proposed_without_a_way_to_restart(open_window):
    window = open_window(on_restart=None)
    choose_language(window, Language.FR)

    with patch("Pytre_Client.app_settings.messagebox.askyesno") as mock_ask:
        window.settings_save()

    mock_ask.assert_not_called()


def test_the_language_compared_is_the_one_at_the_opening_of_the_window(open_window):
    """A save failing after the language was set in memory: the next try still proposes the restart"""
    on_restart = Mock()
    window = open_window(on_restart)
    choose_language(window, Language.FR)
    window.entries[PrefEnum.CACHE_DAYS.json_name].set_value("not a number")

    with patch("Pytre_Client.app_settings.messagebox.showerror"):
        window.settings_save()  # fails on the cache days, after the language was set

    window.entries[PrefEnum.CACHE_DAYS.json_name].set_value("10")
    with patch("Pytre_Client.app_settings.messagebox.askyesno", return_value=True) as mock_ask:
        window.settings_save()

    mock_ask.assert_called_once()
    on_restart.assert_called_once_with()
