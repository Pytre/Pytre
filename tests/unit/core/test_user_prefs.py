"""
Tests for Pytre/user_prefs.py

REGRESSION TESTS:
- Input validation in user preferences (folder paths, csv preferences, updates)
- Csv preferences saved before the presets, moved to a preset
"""

import json
import logging
from datetime import date, datetime
from pathlib import Path

import pytest

from Pytre_Core import i18n
from Pytre_Core.about import AppStage, AppVersion
from Pytre_Core.app_folders import get_config_folder
from Pytre_Core.csv_prefs import CsvPrefs, CsvPreset
from Pytre_Core.formats import CsvFormat, DisplayFormat
from Pytre_Core.i18n import Language
from Pytre_Core.user_prefs import (
    DEFAULT_CACHE_DAYS,
    SETTINGS_FILENAME,
    PrefEnum,
    UserPrefs,
    WindowState,
)
from Pytre_Core.utils import LOGGER_ROOT_NAME

TRANSLATED_LANGUAGES = [language for language in Language if language is not Language.SYSTEM]
ENGLISH_DISPLAY = DisplayFormat(date_format="%Y-%m-%d", thousands_separator=",", decimal_separator=".")
LEGACY_CSV_KEYS = ("csv_date_format", "csv_decimal_separator", "csv_delimiter", "csv_quotechar", "csv_encoding")


@pytest.fixture
def setting_file() -> Path:
    """The user's settings file, in the folders isolated for every unit test - doesn't exist yet"""
    file = get_config_folder() / SETTINGS_FILENAME
    file.parent.mkdir(parents=True, exist_ok=True)
    return file


@pytest.fixture
def active_language(monkeypatch):
    """Makes the language the test gives the active one, as activate_language() does at startup, without loading
    its catalog: the formats only depend on it. English otherwise, as before any activation."""

    def activate(language: Language) -> None:
        monkeypatch.setattr(i18n, "_active", language)

    return activate


@pytest.fixture
def regional_language(monkeypatch):
    """Makes the language the test gives the one of the system's regional format, the one of the System csv
    preset: None for a language without a preset"""

    def set_regional(language: Language | None) -> None:
        monkeypatch.setattr(Language, "from_regional_format", classmethod(lambda _cls: language))

    return set_regional


# ================================================================================
# REGRESSION TESTS - Input Validation
# ================================================================================


@pytest.mark.regression
def test_set_save_as_folder_validates_path(tmp_path):
    """
    Regression test: save_as_folder must be valid directory

    If path doesn't exist or isn't a directory, should fallback to home.
    """
    prefs = UserPrefs()
    nonexistent = tmp_path / "nonexistent"

    # Set non-existent path
    prefs.set(PrefEnum.SAVE_AS_FOLDER, nonexistent, save=False)

    # Should fallback to home directory
    assert prefs.get(PrefEnum.SAVE_AS_FOLDER) == Path.home()


@pytest.mark.regression
def test_set_save_as_folder_accepts_valid_directory(tmp_path):
    """save_as_folder should accept valid existing directory"""
    prefs = UserPrefs()
    valid_dir = tmp_path / "valid"
    valid_dir.mkdir()

    prefs.set(PrefEnum.SAVE_AS_FOLDER, valid_dir, save=False)

    assert prefs.get(PrefEnum.SAVE_AS_FOLDER) == valid_dir


# ================================================================================
# PrefEnum Validation
# ================================================================================


@pytest.mark.unit
def test_set_invalid_key_raises_typeerror():
    """set() should reject non-PrefEnum keys"""
    prefs = UserPrefs()

    with pytest.raises(TypeError, match="is not a valid PrefEnum"):
        prefs.set("not_an_enum", "value", save=False)  # type: ignore


@pytest.mark.unit
def test_get_invalid_key_raises_typeerror():
    """get() should reject non-PrefEnum keys"""
    prefs = UserPrefs()

    with pytest.raises(TypeError, match="is not a valid PrefEnum"):
        prefs.get("not_an_enum")  # type: ignore


@pytest.mark.unit
@pytest.mark.parametrize("pref", list(PrefEnum), ids=lambda pref: pref.name)
def test_pref_enum_matches_user_prefs(pref):
    """Each member must point to an existing UserPrefs attribute and be saved under its json_name"""
    prefs = UserPrefs()

    assert hasattr(prefs, pref.attr_name)
    assert pref.json_name in prefs.to_json()
    assert PrefEnum.from_json_name(pref.json_name) is pref


@pytest.mark.unit
def test_pref_enum_from_json_name_unknown_raises_keyerror():
    with pytest.raises(KeyError):
        PrefEnum.from_json_name("unknown_pref")


# ================================================================================
# Get/Set Functionality
# ================================================================================


@pytest.mark.unit
def test_set_and_get_last_server():
    """Should be able to set and get last_server"""
    prefs = UserPrefs()

    prefs.set(PrefEnum.LAST_SERVER, "TEST_SERVER", save=False)

    assert prefs.get(PrefEnum.LAST_SERVER) == "TEST_SERVER"


@pytest.mark.unit
def test_get_with_default():
    """get() should return default if key not set"""
    prefs = UserPrefs()

    # Reset to ensure clean state
    prefs.set(PrefEnum.LAST_SERVER, "", save=False)

    result = prefs.get(PrefEnum.LAST_SERVER, "default_value")

    # Should return actual value (empty string), not default
    # because key exists
    assert result == ""


@pytest.mark.unit
def test_set_save_as_folder_empty_uses_home():
    """Empty save_as_folder should use home directory"""
    prefs = UserPrefs()

    prefs.set(PrefEnum.SAVE_AS_FOLDER, None, save=False)

    assert prefs.get(PrefEnum.SAVE_AS_FOLDER) == Path.home()


# ================================================================================
# Save/Load Functionality
# ================================================================================


@pytest.mark.unit
def test_to_json_returns_dict():
    """to_json() should return dict with all preferences"""
    prefs = UserPrefs()

    result = prefs.to_json()

    assert isinstance(result, dict)
    assert "save_as_folder" in result
    assert "last_server" in result
    assert "language" in result
    assert "csv_prefs" in result
    assert "csv_presets_shown" in result
    assert "cache_days" in result
    assert not any(key in result for key in LEGACY_CSV_KEYS)


@pytest.mark.unit
def test_save_creates_json_file(tmp_path, monkeypatch):
    """save() should create JSON file with preferences"""
    prefs = UserPrefs()

    # Use temp file
    test_file = tmp_path / "test_prefs.json"
    monkeypatch.setattr(prefs, "file", test_file)

    # Set some values
    prefs.set(PrefEnum.LAST_SERVER, "MY_SERVER", save=False)

    # Save
    success = prefs.save()

    # Verify
    assert success is True
    assert test_file.exists()

    # Read and verify content
    with open(test_file, encoding="utf-8") as f:
        data = json.load(f)

    assert data["last_server"] == "MY_SERVER"


@pytest.mark.unit
def test_load_reads_json_file(tmp_path, monkeypatch):
    """load() should read preferences from JSON file"""
    # Create test file
    test_file = tmp_path / "test_prefs.json"
    test_data = {
        "save_as_folder": str(tmp_path),
        "last_server": "LOADED_SERVER",
    }

    with open(test_file, "w", encoding="utf-8") as f:
        json.dump(test_data, f)

    # Create new prefs instance pointing to test file
    prefs = UserPrefs()
    monkeypatch.setattr(prefs, "file", test_file)

    # Load
    prefs.load()

    # Verify
    assert prefs.get(PrefEnum.LAST_SERVER) == "LOADED_SERVER"
    assert prefs.get(PrefEnum.SAVE_AS_FOLDER) == tmp_path


@pytest.mark.unit
def test_load_handles_missing_file():
    """load() should handle missing file gracefully"""
    prefs = UserPrefs()

    # Point to non-existent file
    prefs.file = Path("/nonexistent/prefs.json")
    # Reset internal state before loading
    prefs._last_server = ""

    # Should not raise error
    prefs.load()

    # Should have default values
    assert prefs.get(PrefEnum.LAST_SERVER) == ""


@pytest.mark.unit
def test_load_handles_invalid_json(tmp_path, monkeypatch):
    """load() should handle corrupted JSON gracefully"""
    test_file = tmp_path / "corrupt.json"
    test_file.write_text("{ invalid json", encoding="utf-8")

    prefs = UserPrefs()
    monkeypatch.setattr(prefs, "file", test_file)
    # Reset internal state before loading
    prefs._last_server = ""

    # Should not raise error
    prefs.load()

    # Should have default values
    assert prefs.get(PrefEnum.LAST_SERVER) == ""


# ================================================================================
# Auto-save Functionality
# ================================================================================


@pytest.mark.unit
def test_set_with_save_true_saves_to_file(tmp_path, monkeypatch):
    """set() with save=True should automatically save to file"""
    prefs = UserPrefs()
    test_file = tmp_path / "auto_save.json"
    monkeypatch.setattr(prefs, "file", test_file)

    # Set with save=True (default)
    prefs.set(PrefEnum.LAST_SERVER, "AUTO_SAVED")

    # File should exist
    assert test_file.exists()

    # Verify content
    with open(test_file, encoding="utf-8") as f:
        data = json.load(f)

    assert data["last_server"] == "AUTO_SAVED"


@pytest.mark.unit
def test_set_with_save_false_does_not_save(tmp_path, monkeypatch):
    """set() with save=False should not save to file"""
    prefs = UserPrefs()
    test_file = tmp_path / "no_save.json"
    monkeypatch.setattr(prefs, "file", test_file)

    # Set with save=False
    prefs.set(PrefEnum.LAST_SERVER, "NOT_SAVED", save=False)

    # File should not exist
    assert not test_file.exists()


# ================================================================================
# Cache Functionality
# ================================================================================


@pytest.mark.unit
def test_set_only_saves_if_changed(tmp_path, monkeypatch):
    """set() should only save if value actually changed (cache optimization)"""
    prefs = UserPrefs()
    test_file = tmp_path / "cache_test.json"
    monkeypatch.setattr(prefs, "file", test_file)

    # First save
    prefs.set(PrefEnum.LAST_SERVER, "SERVER1")
    mtime1 = test_file.stat().st_mtime

    # Wait a tiny bit
    import time

    time.sleep(0.01)

    # Set same value again
    prefs.set(PrefEnum.LAST_SERVER, "SERVER1")
    mtime2 = test_file.stat().st_mtime

    # File should NOT have been modified (cache prevents redundant save)
    assert mtime1 == mtime2


# ================================================================================
# String Representation
# ================================================================================


@pytest.mark.unit
def test_repr_returns_dict_string():
    """__repr__ should return dict string"""
    prefs = UserPrefs()
    result = repr(prefs)

    assert isinstance(result, str)
    assert "cache_days" in result


@pytest.mark.unit
def test_str_returns_json_string():
    """__str__ should return formatted JSON string"""
    prefs = UserPrefs()
    result = str(prefs)

    assert isinstance(result, str)
    # Should be valid JSON
    parsed = json.loads(result)
    assert "cache_days" in parsed


# ================================================================================
# Error Handling
# ================================================================================


@pytest.mark.unit
def test_save_handles_permission_error(tmp_path, monkeypatch):
    """save() should handle permission errors gracefully"""
    prefs = UserPrefs()
    monkeypatch.setattr(prefs, "file", tmp_path / "prefs.json")

    def denied(*_args, **_kwargs):
        raise PermissionError("denied")

    # rather than a read-only folder: under Windows, chmod doesn't stop anyone from writing in a folder
    monkeypatch.setattr("Pytre_Core.user_prefs.open", denied, raising=False)

    assert prefs.save() is False
    assert not prefs.file.exists()


@pytest.mark.regression
def test_legacy_cache_folder_pref_is_ignored_then_dropped_on_save(setting_file, caplog):
    """cache_folder used to be a preference: a settings file still holding it loads without any warning,
    and the key is gone once the preferences are saved again"""
    legacy = {"cache_folder": str(setting_file.parent / ".temp_cache"), "last_server": "LEGACY_SERVER"}
    setting_file.write_text(json.dumps(legacy), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=LOGGER_ROOT_NAME):
        prefs = UserPrefs()

    assert prefs.get(PrefEnum.LAST_SERVER) == "LEGACY_SERVER"
    assert [r.message for r in caplog.records if r.levelno >= logging.WARNING] == []

    prefs.save()

    assert "cache_folder" not in json.loads(setting_file.read_text(encoding="utf-8"))


# ================================================================================
# UserPrefs - language
# ================================================================================


@pytest.mark.unit
def test_language_defaults_to_the_system_one():
    assert UserPrefs().get(PrefEnum.LANGUAGE) is Language.SYSTEM


@pytest.mark.unit
@pytest.mark.parametrize("value", [Language.FR, "fr"])
def test_set_language_accepts_a_language_or_its_value(value):
    prefs = UserPrefs()

    prefs.set(PrefEnum.LANGUAGE, value, save=False)

    assert prefs.get(PrefEnum.LANGUAGE) is Language.FR


@pytest.mark.unit
@pytest.mark.parametrize("value", ["de", "fr_FR", "", None])
def test_set_invalid_language_raises_and_keeps_previous_value(value):
    """Strict, unlike Language.from_code(): a value other than the stored ones is refused, not read as English"""
    prefs = UserPrefs()

    with pytest.raises(ValueError):
        prefs.set(PrefEnum.LANGUAGE, value, save=False)

    assert prefs.get(PrefEnum.LANGUAGE) is Language.SYSTEM


@pytest.mark.unit
def test_language_saved_and_reloaded(setting_file):
    prefs = UserPrefs()
    prefs.set(PrefEnum.LANGUAGE, Language.FR, save=False)
    assert prefs.save() is True

    assert json.loads(setting_file.read_text(encoding="utf-8"))["language"] == "fr"
    assert UserPrefs().get(PrefEnum.LANGUAGE) is Language.FR


@pytest.mark.unit
def test_load_invalid_language_uses_the_system_one(setting_file):
    setting_file.write_text(json.dumps({"language": "de"}), encoding="utf-8")

    assert UserPrefs().get(PrefEnum.LANGUAGE) is Language.SYSTEM


@pytest.mark.unit
@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ({"language": "fr"}, Language.FR),
        ({"LANGUAGE": "en"}, Language.EN),  # keys read in lower case, as load() does
        ({"language": "de"}, Language.SYSTEM),
        ({"language": None}, Language.SYSTEM),
        ({"last_server": "SRV1"}, Language.SYSTEM),
    ],
)
def test_get_language_from_file(setting_file, content, expected):
    """Read alone, before the language is activated and the preferences are loaded with its defaults"""
    setting_file.write_text(json.dumps(content), encoding="utf-8")

    assert UserPrefs.get_language_from_file() is expected


@pytest.mark.unit
def test_get_language_from_file_without_a_file_is_the_system_one(setting_file):
    assert not setting_file.exists()

    assert UserPrefs.get_language_from_file() is Language.SYSTEM


@pytest.mark.unit
def test_get_language_from_an_unreadable_file_is_the_system_one(setting_file, caplog):
    setting_file.write_text("{not json", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=LOGGER_ROOT_NAME):
        assert UserPrefs.get_language_from_file() is Language.SYSTEM

    assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 1


@pytest.mark.unit
def test_get_language_from_file_never_writes_it(setting_file):
    content = json.dumps({"language": "fr", "date_format": "%d/%m/%Y"})  # a legacy name, rewritten by a save
    setting_file.write_text(content, encoding="utf-8")

    UserPrefs.get_language_from_file()

    assert setting_file.read_text(encoding="utf-8") == content


# ================================================================================
# UserPrefs - display format
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize("language", TRANSLATED_LANGUAGES)
def test_display_format_is_the_one_of_the_active_language(active_language, language):
    active_language(language)

    assert UserPrefs().display_format == DisplayFormat(
        date_format=language.profile.display_date_format,
        thousands_separator=language.profile.display_thousands_separator,
        decimal_separator=language.profile.display_decimal_separator,
    )


@pytest.mark.unit
def test_display_format_ignores_the_language_chosen_until_the_next_start(active_language):
    """A language chosen applies at the next start only, its formats with it"""
    active_language(Language.EN)
    prefs = UserPrefs()

    prefs.set(PrefEnum.LANGUAGE, Language.FR, save=False)

    assert prefs.display_format == ENGLISH_DISPLAY


@pytest.mark.unit
def test_display_format_ignores_the_csv_format(active_language):
    active_language(Language.EN)
    prefs = UserPrefs()

    prefs.set(PrefEnum.CSV_PREFS, CsvPrefs(preset=Language.FR), save=False)

    assert prefs.display_format == ENGLISH_DISPLAY


# ================================================================================
# UserPrefs - csv preferences
# ================================================================================


@pytest.mark.unit
def test_csv_prefs_default_to_the_system_preset(regional_language):
    regional_language(Language.FR)

    prefs = UserPrefs()

    assert prefs.get(PrefEnum.CSV_PREFS).preset is CsvPreset.SYSTEM
    assert prefs.csv_format == CsvPrefs().format_of(Language.FR)


@pytest.mark.unit
def test_csv_format_is_the_one_of_the_preset_used():
    prefs = UserPrefs()
    csv_prefs = CsvPrefs(custom=CsvFormat(delimiter="|"))

    csv_prefs.use_preset(CsvPreset.CUSTOM)
    prefs.set(PrefEnum.CSV_PREFS, csv_prefs, save=False)

    assert prefs.csv_format == CsvFormat(delimiter="|")


@pytest.mark.unit
def test_set_csv_prefs_accepts_their_json():
    prefs = UserPrefs()

    prefs.set(PrefEnum.CSV_PREFS, CsvPrefs(preset=CsvPreset.STANDARD).to_json(), save=False)

    assert prefs.get(PrefEnum.CSV_PREFS).preset is CsvPreset.STANDARD


@pytest.mark.unit
@pytest.mark.parametrize("value", ["fr", None, 1, ["standard"]])
def test_set_invalid_csv_prefs_raises_and_keeps_previous_value(value):
    prefs = UserPrefs()
    previous = prefs.get(PrefEnum.CSV_PREFS)

    with pytest.raises(TypeError):
        prefs.set(PrefEnum.CSV_PREFS, value, save=False)

    assert prefs.get(PrefEnum.CSV_PREFS) is previous


@pytest.mark.unit
def test_csv_prefs_saved_and_reloaded(setting_file):
    prefs = UserPrefs()
    csv_prefs = CsvPrefs(custom=CsvFormat(delimiter="|", encoding="latin-1"))
    csv_prefs.use_preset(Language.FR)
    prefs.set(PrefEnum.CSV_PREFS, csv_prefs, save=False)
    assert prefs.save() is True

    data = json.loads(setting_file.read_text(encoding="utf-8"))
    assert data["csv_prefs"] == csv_prefs.to_json()

    reloaded = UserPrefs().get(PrefEnum.CSV_PREFS)
    assert reloaded.to_json() == csv_prefs.to_json()


@pytest.mark.unit
def test_a_preset_used_on_the_csv_prefs_got_is_saved_by_set(setting_file):
    """The csv preferences got are the user's own: a preset used on them then set() saves it, as a list of the
    interface changing the preset at once does"""
    prefs = UserPrefs()
    prefs.save()

    csv_prefs: CsvPrefs = prefs.get(PrefEnum.CSV_PREFS)
    csv_prefs.use_preset(CsvPreset.STANDARD)
    prefs.set(PrefEnum.CSV_PREFS, csv_prefs)

    assert json.loads(setting_file.read_text(encoding="utf-8"))["csv_prefs"]["preset"] == "standard"


@pytest.mark.unit
@pytest.mark.parametrize("value", ["fr", ["standard"], 1])
def test_load_invalid_csv_prefs_uses_the_defaults(setting_file, caplog, value):
    setting_file.write_text(json.dumps({"csv_prefs": value}), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=LOGGER_ROOT_NAME):
        prefs = UserPrefs()

    assert prefs.get(PrefEnum.CSV_PREFS).preset is CsvPreset.SYSTEM
    assert "Invalid value for 'csv_prefs'" in caplog.text


@pytest.mark.unit
def test_csv_presets_hidden_by_default():
    assert UserPrefs().get(PrefEnum.CSV_PRESETS_SHOWN) is False


@pytest.mark.unit
def test_csv_presets_shown_saved_and_reloaded(setting_file):
    UserPrefs().set(PrefEnum.CSV_PRESETS_SHOWN, True)

    assert json.loads(setting_file.read_text(encoding="utf-8"))["csv_presets_shown"] is True
    assert UserPrefs().get(PrefEnum.CSV_PRESETS_SHOWN) is True


@pytest.mark.unit
def test_set_csv_presets_shown_leaves_the_other_booleans_alone():
    """The booleans share a branch of set(): each must write its own attribute"""
    prefs = UserPrefs()

    prefs.set(PrefEnum.CSV_PRESETS_SHOWN, True, save=False)

    assert prefs.get(PrefEnum.CSV_PRESETS_SHOWN) is True
    assert prefs.get(PrefEnum.UPDATE_CHECK) is True
    assert prefs.get(PrefEnum.WINDOW_REMEMBER) is True


@pytest.mark.unit
@pytest.mark.parametrize("value", ["true", 1, None])
def test_set_csv_presets_shown_rejects_non_booleans(value):
    prefs = UserPrefs()

    with pytest.raises(TypeError):
        prefs.set(PrefEnum.CSV_PRESETS_SHOWN, value, save=False)

    assert prefs.get(PrefEnum.CSV_PRESETS_SHOWN) is False


@pytest.mark.unit
def test_load_invalid_csv_presets_shown_keeps_them_hidden(setting_file, caplog):
    setting_file.write_text(json.dumps({"csv_presets_shown": "true"}), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=LOGGER_ROOT_NAME):
        prefs = UserPrefs()

    assert prefs.get(PrefEnum.CSV_PRESETS_SHOWN) is False
    assert "Invalid value for 'csv_presets_shown'" in caplog.text


# ================================================================================
# UserPrefs - csv preferences saved before the presets
# ================================================================================

FRENCH_LEGACY_CSV_PREFS = {
    "csv_date_format": "%d/%m/%Y",
    "csv_decimal_separator": ",",
    "csv_delimiter": ";",
    "csv_quotechar": '"',
    "csv_encoding": "utf-8-sig",
}


@pytest.mark.regression
def test_legacy_csv_prefs_equal_to_a_language_move_to_its_preset_then_are_dropped_on_save(
    setting_file, regional_language
):
    """Unlike System's values: Standard's, without any value read nor language of the regional format"""
    regional_language(None)
    setting_file.write_text(json.dumps(FRENCH_LEGACY_CSV_PREFS), encoding="utf-8")

    prefs = UserPrefs()

    csv_prefs: CsvPrefs = prefs.get(PrefEnum.CSV_PREFS)
    assert csv_prefs.preset is Language.FR
    assert csv_prefs.custom == CsvFormat.from_dict({key[4:]: value for key, value in FRENCH_LEGACY_CSV_PREFS.items()})

    prefs.save()
    data = json.loads(setting_file.read_text(encoding="utf-8"))
    assert data["csv_prefs"]["preset"] == "fr"
    assert not set(FRENCH_LEGACY_CSV_PREFS) & set(data)


@pytest.mark.regression
def test_legacy_csv_prefs_equal_to_the_system_preset_move_to_it(setting_file, regional_language):
    """Before the French preset they equal too: here System's values are those of the French regional format"""
    regional_language(Language.FR)
    setting_file.write_text(json.dumps(FRENCH_LEGACY_CSV_PREFS), encoding="utf-8")

    prefs = UserPrefs()

    assert prefs.get(PrefEnum.CSV_PREFS).preset is CsvPreset.SYSTEM
    prefs.save()
    assert json.loads(setting_file.read_text(encoding="utf-8"))["csv_prefs"]["preset"] == "system"


@pytest.mark.regression
def test_legacy_csv_prefs_unlike_any_language_move_to_the_custom_preset(setting_file):
    setting_file.write_text(json.dumps(FRENCH_LEGACY_CSV_PREFS | {"csv_delimiter": "|"}), encoding="utf-8")

    csv_prefs: CsvPrefs = UserPrefs().get(PrefEnum.CSV_PREFS)

    assert csv_prefs.preset is CsvPreset.CUSTOM
    assert csv_prefs.format.delimiter == "|"


@pytest.mark.regression
def test_legacy_csv_names_before_their_csv_prefix_are_read(setting_file, active_language):
    """date_format and decimal_separator were the names of the csv date format and decimal separator"""
    active_language(Language.EN)
    legacy = {"date_format": "%d.%m.%Y", "decimal_separator": ",", "csv_delimiter": ";"}
    setting_file.write_text(json.dumps(legacy), encoding="utf-8")

    csv_format = UserPrefs().csv_format

    assert (csv_format.date_format, csv_format.decimal_separator) == ("%d.%m.%Y", ",")


@pytest.mark.regression
def test_csv_prefs_win_over_the_legacy_ones(setting_file):
    content = FRENCH_LEGACY_CSV_PREFS | {"csv_prefs": CsvPrefs(preset=CsvPreset.STANDARD).to_json()}
    setting_file.write_text(json.dumps(content), encoding="utf-8")

    assert UserPrefs().get(PrefEnum.CSV_PREFS).preset is CsvPreset.STANDARD


@pytest.mark.regression
def test_without_csv_prefs_the_system_preset_is_used(setting_file):
    setting_file.write_text(json.dumps({"language": "fr"}), encoding="utf-8")

    assert UserPrefs().get(PrefEnum.CSV_PREFS).preset is CsvPreset.SYSTEM


# ================================================================================
# UserPrefs - cache expiration
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(("days", "expected"), [(0, 0), (10, 10), ("0", 0), ("30", 30)])
def test_validate_cache_expiration_days_valid(days, expected):
    assert UserPrefs.validate_cache_expiration_days(days) == expected


@pytest.mark.unit
@pytest.mark.parametrize("days", [-1, "-1", "abc", "", "1.5", 1.5, None, True])
def test_validate_cache_expiration_days_invalid_raises_error(days):
    with pytest.raises(ValueError, match="Invalid days of cache to keep"):
        UserPrefs.validate_cache_expiration_days(days)


@pytest.mark.unit
def test_cache_expiration_default():
    assert UserPrefs().get(PrefEnum.CACHE_DAYS) == DEFAULT_CACHE_DAYS


@pytest.mark.unit
def test_set_invalid_cache_expiration_raises_and_keeps_previous_value():
    prefs = UserPrefs()
    previous = prefs.get(PrefEnum.CACHE_DAYS)

    with pytest.raises(ValueError):
        prefs.set(PrefEnum.CACHE_DAYS, "abc", save=False)

    assert prefs.get(PrefEnum.CACHE_DAYS) == previous


@pytest.mark.unit
def test_set_cache_expiration_days_converts_to_int():
    prefs = UserPrefs()

    prefs.set(PrefEnum.CACHE_DAYS, "30", save=False)

    assert prefs.get(PrefEnum.CACHE_DAYS) == 30


@pytest.mark.unit
def test_cache_expiration_saved_and_reloaded(setting_file):
    prefs = UserPrefs()
    prefs.set(PrefEnum.CACHE_DAYS, "30", save=False)
    assert prefs.save() is True

    assert json.loads(setting_file.read_text(encoding="utf-8"))["cache_days"] == 30
    assert UserPrefs().get(PrefEnum.CACHE_DAYS) == 30


@pytest.mark.unit
def test_load_invalid_cache_expiration_uses_the_default(setting_file):
    setting_file.write_text(json.dumps({"cache_days": "abc"}), encoding="utf-8")

    assert UserPrefs().get(PrefEnum.CACHE_DAYS) == DEFAULT_CACHE_DAYS


# ================================================================================
# UserPrefs - updates
# ================================================================================


@pytest.mark.unit
def test_update_prefs_defaults():
    prefs = UserPrefs()

    assert prefs.get(PrefEnum.UPDATE_CHECK) is True
    assert prefs.get(PrefEnum.UPDATE_CHANNEL) is AppStage.RELEASE
    assert prefs.get(PrefEnum.UPDATE_SKIPPED) == ""
    assert prefs.get(PrefEnum.UPDATE_BLOCKED) == ""
    assert prefs.get(PrefEnum.UPDATE_BLOCKED_AT) is None


@pytest.mark.unit
@pytest.mark.parametrize(
    "value, expected",
    [(AppStage.BETA, AppStage.BETA), ("BETA", AppStage.BETA), ("rc", AppStage.RC), (1, AppStage.ALPHA)],
)
def test_set_update_channel_accepts_a_stage_its_name_or_its_number(value, expected):
    prefs = UserPrefs()

    prefs.set(PrefEnum.UPDATE_CHANNEL, value, save=False)

    assert prefs.get(PrefEnum.UPDATE_CHANNEL) is expected


@pytest.mark.unit
@pytest.mark.parametrize("value", ["gamma", "", 9])
def test_set_invalid_update_channel_raises_and_keeps_previous_value(value):
    prefs = UserPrefs()
    prefs.set(PrefEnum.UPDATE_CHANNEL, AppStage.BETA, save=False)

    with pytest.raises(ValueError):
        prefs.set(PrefEnum.UPDATE_CHANNEL, value, save=False)

    assert prefs.get(PrefEnum.UPDATE_CHANNEL) is AppStage.BETA


@pytest.mark.unit
@pytest.mark.parametrize("value", [True, False])
def test_set_update_check_accepts_booleans(value):
    prefs = UserPrefs()

    prefs.set(PrefEnum.UPDATE_CHECK, value, save=False)

    assert prefs.get(PrefEnum.UPDATE_CHECK) is value


@pytest.mark.unit
@pytest.mark.parametrize("value", ["false", "True", 0, 1, None])
def test_set_update_check_rejects_non_booleans(value):
    prefs = UserPrefs()

    with pytest.raises(TypeError, match="Boolean expected"):
        prefs.set(PrefEnum.UPDATE_CHECK, value, save=False)

    assert prefs.get(PrefEnum.UPDATE_CHECK) is True


UPDATE_VERSION_PREFS = pytest.mark.parametrize(
    "key", [PrefEnum.UPDATE_SKIPPED, PrefEnum.UPDATE_BLOCKED], ids=lambda key: key.name
)


@pytest.mark.unit
@UPDATE_VERSION_PREFS
@pytest.mark.parametrize(
    "value, expected",
    [("2.0.0-beta.3", "2.0.0-beta.3"), ("2.1.0", "2.1.0"), ("", ""), (None, "")],
)
def test_set_update_skipped_or_blocked_accepts_a_version_or_nothing(key, value, expected):
    prefs = UserPrefs()

    prefs.set(key, value, save=False)

    assert prefs.get(key) == expected
    if expected:
        assert AppVersion.build_from_string(prefs.get(key)) == AppVersion.build_from_string(value)


@pytest.mark.unit
@UPDATE_VERSION_PREFS
@pytest.mark.parametrize("value", ["not a version", "2.0", "2.0.0_BETA.2"])
def test_set_invalid_update_skipped_or_blocked_raises_and_keeps_previous_value(key, value):
    prefs = UserPrefs()
    prefs.set(key, "2.0.0", save=False)

    with pytest.raises(ValueError):
        prefs.set(key, value, save=False)

    assert prefs.get(key) == "2.0.0"


@pytest.mark.unit
@pytest.mark.parametrize(
    "value, expected",
    [
        ("2026-12-20", date(2026, 12, 20)),
        (date(2026, 12, 20), date(2026, 12, 20)),
        (datetime(2026, 12, 20, 23, 59), date(2026, 12, 20)),
        ("", None),
        (None, None),
    ],
    ids=["iso string", "date", "datetime loses its time", "empty string", "none"],
)
def test_validate_day_valid(value, expected):
    assert UserPrefs.validate_day(value) == expected


@pytest.mark.unit
@pytest.mark.parametrize("value", ["2026-13-01", "20/12/2026", "yesterday", 20261220, True, ["2026-12-20"]])
def test_validate_day_invalid_raises_error(value):
    with pytest.raises(ValueError, match="Invalid day"):
        UserPrefs.validate_day(value)


@pytest.mark.unit
def test_set_invalid_update_blocked_at_raises_and_keeps_previous_value():
    prefs = UserPrefs()
    prefs.set(PrefEnum.UPDATE_BLOCKED_AT, date(2026, 12, 20), save=False)

    with pytest.raises(ValueError):
        prefs.set(PrefEnum.UPDATE_BLOCKED_AT, "2026-02-30", save=False)

    assert prefs.get(PrefEnum.UPDATE_BLOCKED_AT) == date(2026, 12, 20)


@pytest.mark.unit
def test_update_prefs_saved_and_reloaded(setting_file):
    """The channel is saved by name, never by its number, the day a version was blocked as 'YYYY-MM-DD'"""

    prefs = UserPrefs()
    prefs.set(PrefEnum.UPDATE_CHECK, False, save=False)
    prefs.set(PrefEnum.UPDATE_CHANNEL, AppStage.BETA, save=False)
    prefs.set(PrefEnum.UPDATE_SKIPPED, "2.0.0-beta.3", save=False)
    prefs.set(PrefEnum.UPDATE_BLOCKED, "2.0.1", save=False)
    prefs.set(PrefEnum.UPDATE_BLOCKED_AT, date(2026, 12, 20), save=False)
    assert prefs.save() is True

    data = json.loads(setting_file.read_text(encoding="utf-8"))
    assert data["update_check"] is False
    assert data["update_channel"] == "BETA"
    assert data["update_skipped"] == "2.0.0-beta.3"
    assert data["update_blocked"] == "2.0.1"
    assert data["update_blocked_at"] == "2026-12-20"

    reloaded = UserPrefs()
    assert reloaded.get(PrefEnum.UPDATE_CHECK) is False
    assert reloaded.get(PrefEnum.UPDATE_CHANNEL) is AppStage.BETA
    assert reloaded.get(PrefEnum.UPDATE_SKIPPED) == "2.0.0-beta.3"
    assert reloaded.get(PrefEnum.UPDATE_BLOCKED) == "2.0.1"
    assert reloaded.get(PrefEnum.UPDATE_BLOCKED_AT) == date(2026, 12, 20)


@pytest.mark.unit
def test_load_invalid_update_prefs_use_defaults(setting_file):
    invalid = {
        "update_check": "no",
        "update_channel": "nightly",
        "update_skipped": "v.2.0.0_BETA.2",
        "update_blocked": "2.0",
        "update_blocked_at": "20/12/2026",
    }
    setting_file.write_text(json.dumps(invalid), encoding="utf-8")

    prefs = UserPrefs()

    assert prefs.get(PrefEnum.UPDATE_CHECK) is True
    assert prefs.get(PrefEnum.UPDATE_CHANNEL) is AppStage.RELEASE
    assert prefs.get(PrefEnum.UPDATE_SKIPPED) == ""
    assert prefs.get(PrefEnum.UPDATE_BLOCKED) == ""
    assert prefs.get(PrefEnum.UPDATE_BLOCKED_AT) is None


@pytest.mark.unit
@pytest.mark.parametrize("pref", list(PrefEnum), ids=lambda pref: pref.name)
def test_pref_enum_attribute_name_is_derived_from_json_name(pref):
    assert pref.json_name == pref.value
    assert pref.attr_name == f"_{pref.json_name}"


# ================================================================================
# UserPrefs - window
# ================================================================================


@pytest.mark.unit
def test_window_prefs_defaults():
    """Remembered by default, nothing remembered yet: the window opens centered"""
    prefs = UserPrefs()

    assert prefs.get(PrefEnum.WINDOW_REMEMBER) is True
    assert prefs.get(PrefEnum.WINDOW_GEOMETRY) == ""
    assert prefs.get(PrefEnum.WINDOW_STATE) is WindowState.NORMAL


@pytest.mark.unit
def test_set_window_remember_leaves_the_update_check_alone():
    """Both booleans share a branch of set(): each must write its own attribute"""
    prefs = UserPrefs()

    prefs.set(PrefEnum.WINDOW_REMEMBER, False, save=False)

    assert prefs.get(PrefEnum.WINDOW_REMEMBER) is False
    assert prefs.get(PrefEnum.UPDATE_CHECK) is True


@pytest.mark.unit
@pytest.mark.parametrize("value", ["yes", 1, None])
def test_set_window_remember_rejects_non_booleans(value):
    prefs = UserPrefs()

    with pytest.raises(TypeError):
        prefs.set(PrefEnum.WINDOW_REMEMBER, value, save=False)

    assert prefs.get(PrefEnum.WINDOW_REMEMBER) is True


@pytest.mark.unit
@pytest.mark.parametrize("geometry", ["", "1100x750+10+20", "800x600+-8+-8", "1280x1024+-1920+0"])
def test_validate_geometry_valid(geometry):
    assert UserPrefs.validate_geometry(geometry) == geometry


@pytest.mark.unit
@pytest.mark.parametrize(
    "geometry",
    ["1100x750", "+10+20", "0x750+10+20", "1100x0+10+20", "1100x750-8+0", "1100x750+10+20 ", "abc", None, 1100],
)
def test_validate_geometry_invalid_raises_error(geometry):
    with pytest.raises(ValueError, match="Invalid window geometry"):
        UserPrefs.validate_geometry(geometry)


@pytest.mark.unit
@pytest.mark.parametrize("value", [WindowState.ZOOMED, "zoomed"])
def test_set_window_state_accepts_a_state_or_its_value(value):
    prefs = UserPrefs()

    prefs.set(PrefEnum.WINDOW_STATE, value, save=False)

    assert prefs.get(PrefEnum.WINDOW_STATE) is WindowState.ZOOMED


@pytest.mark.unit
@pytest.mark.parametrize("key, value", [(PrefEnum.WINDOW_GEOMETRY, "big"), (PrefEnum.WINDOW_STATE, "iconic")])
def test_set_invalid_window_pref_raises_and_keeps_previous_value(key, value):
    prefs = UserPrefs()
    previous = prefs.get(key)

    with pytest.raises(ValueError):
        prefs.set(key, value, save=False)

    assert prefs.get(key) == previous


@pytest.mark.unit
def test_window_prefs_saved_and_reloaded(setting_file):
    """The state is saved by its value, as Tk names it"""
    prefs = UserPrefs()
    prefs.set(PrefEnum.WINDOW_REMEMBER, False, save=False)
    prefs.set(PrefEnum.WINDOW_GEOMETRY, "1280x900+-1920+40", save=False)
    prefs.set(PrefEnum.WINDOW_STATE, WindowState.ZOOMED, save=False)
    assert prefs.save() is True

    data = json.loads(setting_file.read_text(encoding="utf-8"))
    assert data["window_remember"] is False
    assert data["window_geometry"] == "1280x900+-1920+40"
    assert data["window_state"] == "zoomed"

    reloaded = UserPrefs()
    assert reloaded.get(PrefEnum.WINDOW_REMEMBER) is False
    assert reloaded.get(PrefEnum.WINDOW_GEOMETRY) == "1280x900+-1920+40"
    assert reloaded.get(PrefEnum.WINDOW_STATE) is WindowState.ZOOMED


@pytest.mark.unit
def test_load_invalid_window_prefs_use_defaults(setting_file):
    invalid = {"window_remember": "no", "window_geometry": "1100x750", "window_state": "iconic"}
    setting_file.write_text(json.dumps(invalid), encoding="utf-8")

    prefs = UserPrefs()

    assert prefs.get(PrefEnum.WINDOW_REMEMBER) is True
    assert prefs.get(PrefEnum.WINDOW_GEOMETRY) == ""
    assert prefs.get(PrefEnum.WINDOW_STATE) is WindowState.NORMAL
