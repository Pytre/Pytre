"""
Tests for Pytre_Client/app_settings.py: the lists of the user preferences window, the csv format block and the
restart proposed when the language changes. Against a real (hidden) Tk window, since a display is available.
"""

from tkinter import ttk
from unittest.mock import Mock, patch

import pytest

from Pytre_Client.app_settings import CSV_ENCODING_KEY, CSV_FIELD_KEYS, CSV_PRESET_KEY, UserPrefsWindow
from Pytre_Core import i18n
from Pytre_Core.csv_prefs import CsvPrefs, CsvPreset
from Pytre_Core.formats import CsvFormat
from Pytre_Core.i18n import Language
from Pytre_Core.user_prefs import PrefEnum, UserPrefs

pytestmark = pytest.mark.unit

LANGUAGE_KEY = PrefEnum.LANGUAGE.json_name
CACHE_DAYS_KEY = PrefEnum.CACHE_DAYS.json_name


@pytest.fixture(autouse=True)
def english_active(monkeypatch):
    """English as the active language, as before any activation: whatever a former test activated"""
    monkeypatch.setattr(i18n, "_active", Language.EN)


@pytest.fixture(autouse=True)
def french_regional_format(monkeypatch):
    """A French regional format, the one of the System csv preset, whatever the machine running the tests"""
    monkeypatch.setattr(Language, "from_regional_format", classmethod(lambda _cls: Language.FR))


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

    assert labels[0] == f"System ({Language.SYSTEM.effective().native_name})"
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
    entry = open_window().entries[CACHE_DAYS_KEY]

    entry.set_value("30")

    assert entry.get_value() == "30"


# ================================================================================
# The csv format
# ================================================================================


def csv_combobox(window: UserPrefsWindow) -> ttk.Combobox:
    combobox = window.entries[CSV_PRESET_KEY].w_entry
    assert isinstance(combobox, ttk.Combobox)
    return combobox


def choose_csv_preset(window: UserPrefsWindow, preset: CsvPreset | Language) -> None:
    """Selects `preset` as the user does, the event of the list included"""
    window.entries[CSV_PRESET_KEY].set_value(preset.value)
    csv_combobox(window).event_generate("<<ComboboxSelected>>")


def csv_texts(window: UserPrefsWindow) -> dict[str, str]:
    """Texts of the csv entries showing the format of the preset, by CsvFormat field"""
    return {field_name: window.entries[key].w_var.get() for key, field_name in CSV_FIELD_KEYS.items()}


def csv_states(window: UserPrefsWindow) -> set[str]:
    return {str(window.entries[key].w_entry.cget("state")) for key in CSV_FIELD_KEYS}


def type_csv_texts(window: UserPrefsWindow, **texts: str) -> None:
    for key, field_name in CSV_FIELD_KEYS.items():
        if field_name in texts:
            window.entries[key].w_var.set(texts[field_name])


def saved_csv_prefs() -> CsvPrefs:
    """The csv preferences of the file, as the next start reads them"""
    return UserPrefs().get(PrefEnum.CSV_PREFS)


def test_csv_presets_are_listed_in_the_order_of_the_csv_prefs(open_window, prefs):
    expected = [CsvPrefs.label_of(preset) for preset in prefs.get(PrefEnum.CSV_PREFS).ordered_presets_list()]

    labels = list(csv_combobox(open_window()).cget("values"))

    assert labels == expected
    assert labels[:3] == ["System", "Standard", "Custom"]


def test_csv_preset_list_cannot_be_typed_in(open_window):
    assert str(csv_combobox(open_window()).cget("state")) == "readonly"


@pytest.mark.parametrize("preset", [CsvPreset.SYSTEM, CsvPreset.STANDARD, CsvPreset.CUSTOM, Language.EN])
def test_the_saved_csv_preset_is_selected_with_its_values(open_window, prefs, preset):
    csv_prefs = CsvPrefs(custom=CsvFormat(delimiter="|"))
    csv_prefs.use_preset(preset)
    prefs.set(PrefEnum.CSV_PREFS, csv_prefs, save=False)

    window = open_window()

    assert window.entries[CSV_PRESET_KEY].get_value() == preset.value
    assert csv_texts(window) == {name: csv_prefs.format_of(preset).to_dict()[name] for name in CSV_FIELD_KEYS.values()}


def test_the_values_of_a_preset_are_greyed(open_window):
    window = open_window()

    for preset in (CsvPreset.SYSTEM, CsvPreset.STANDARD, Language.EN):
        choose_csv_preset(window, preset)
        assert csv_states(window) == {"disabled"}


def test_the_values_of_custom_can_be_typed(open_window):
    window = open_window()

    choose_csv_preset(window, CsvPreset.CUSTOM)

    assert csv_states(window) == {"normal"}


def test_choosing_a_preset_shows_its_values(open_window):
    window = open_window()

    choose_csv_preset(window, CsvPreset.STANDARD)

    assert csv_texts(window)["delimiter"] == ","
    assert csv_texts(window)["date_format"] == "%Y-%m-%d"


def test_the_values_typed_for_custom_are_found_back_after_looking_at_another_preset(open_window):
    window = open_window()
    choose_csv_preset(window, CsvPreset.CUSTOM)
    type_csv_texts(window, delimiter="|", date_format="%d.%m.%Y")

    choose_csv_preset(window, Language.EN)
    choose_csv_preset(window, CsvPreset.CUSTOM)

    assert (csv_texts(window)["delimiter"], csv_texts(window)["date_format"]) == ("|", "%d.%m.%Y")


def test_the_encoding_can_always_be_typed(open_window):
    window = open_window()

    for preset in (CsvPreset.SYSTEM, CsvPreset.CUSTOM, Language.EN):
        choose_csv_preset(window, preset)
        assert str(window.entries[CSV_ENCODING_KEY].w_entry.cget("state")) == "normal"


def test_the_saved_encoding_is_shown(open_window, prefs):
    csv_prefs = CsvPrefs()
    csv_prefs.encoding = "cp1252"
    prefs.set(PrefEnum.CSV_PREFS, csv_prefs, save=False)

    assert open_window().entries[CSV_ENCODING_KEY].get_value() == "cp1252"


def test_a_preset_chosen_is_saved(open_window):
    window = open_window()
    choose_csv_preset(window, Language.EN)

    window.settings_save()

    assert saved_csv_prefs().preset is Language.EN
    assert not window.winfo_exists()


def test_the_values_typed_for_custom_are_saved_when_custom_is_chosen(open_window):
    window = open_window()
    choose_csv_preset(window, CsvPreset.CUSTOM)
    type_csv_texts(window, delimiter="|", quotechar="'", date_format="%d.%m.%Y", decimal_separator=".")

    window.settings_save()

    csv_prefs = saved_csv_prefs()
    assert csv_prefs.preset is CsvPreset.CUSTOM
    assert csv_prefs.format == CsvFormat(delimiter="|", quotechar="'", date_format="%d.%m.%Y", decimal_separator=".")


def test_the_values_typed_for_custom_are_left_when_another_preset_is_chosen(open_window, prefs):
    custom_before = prefs.get(PrefEnum.CSV_PREFS).custom
    window = open_window()
    choose_csv_preset(window, CsvPreset.CUSTOM)
    type_csv_texts(window, delimiter="|")
    choose_csv_preset(window, CsvPreset.STANDARD)

    window.settings_save()

    csv_prefs = saved_csv_prefs()
    assert csv_prefs.preset is CsvPreset.STANDARD
    assert csv_prefs.custom == custom_before


def test_the_encoding_is_saved_whatever_the_preset(open_window):
    window = open_window()
    choose_csv_preset(window, Language.FR)
    window.entries[CSV_ENCODING_KEY].set_value("utf-8")

    window.settings_save()

    assert saved_csv_prefs().format.encoding == "utf-8"
    assert saved_csv_prefs().preset is Language.FR


@pytest.mark.parametrize(
    ("custom_texts", "encoding"),
    [({"delimiter": ";;"}, "utf-8"), ({"delimiter": '"'}, "utf-8"), ({}, "not-a-real-encoding")],
    ids=["delimiter too long", "delimiter as the quote character", "unknown encoding"],
)
def test_unusable_csv_values_are_shown_and_nothing_is_saved(open_window, prefs, custom_texts, encoding):
    prefs.save()
    window = open_window()
    choose_csv_preset(window, CsvPreset.CUSTOM)
    type_csv_texts(window, **custom_texts)
    window.entries[CSV_ENCODING_KEY].set_value(encoding)
    choose_language(window, Language.FR)

    with patch("Pytre_Client.app_settings.messagebox.showerror") as mock_error:
        window.settings_save()

    mock_error.assert_called_once()
    assert window.winfo_exists()
    assert saved_csv_prefs().preset is CsvPreset.SYSTEM
    assert UserPrefs().get(PrefEnum.LANGUAGE) is Language.SYSTEM  # nothing else saved either


def test_the_csv_prefs_of_the_user_change_only_once_saved(open_window, prefs):
    """The window works on a copy: closed without saving, the preferences in use are left as they were"""
    window = open_window()
    choose_csv_preset(window, CsvPreset.CUSTOM)
    type_csv_texts(window, delimiter="|")
    window.entries[CSV_ENCODING_KEY].set_value("utf-8")

    window.app_exit()

    csv_prefs: CsvPrefs = prefs.get(PrefEnum.CSV_PREFS)
    assert csv_prefs.preset is CsvPreset.SYSTEM
    assert csv_prefs.format == CsvPrefs().format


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
    window.entries[CACHE_DAYS_KEY].set_value("30")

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
    window.entries[CACHE_DAYS_KEY].set_value("not a number")

    with patch("Pytre_Client.app_settings.messagebox.showerror"):
        window.settings_save()  # fails on the cache days, after the language was set

    window.entries[CACHE_DAYS_KEY].set_value("10")
    with patch("Pytre_Client.app_settings.messagebox.askyesno", return_value=True) as mock_ask:
        window.settings_save()

    mock_ask.assert_called_once()
    on_restart.assert_called_once_with()
