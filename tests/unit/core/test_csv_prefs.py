"""
Tests for Pytre_Core/csv_prefs.py: the csv format chosen by the user among presets

REGRESSION TESTS:
- Csv preferences saved before the presets, moved to a preset
"""

import logging

import pytest

from Pytre_Core import i18n
from Pytre_Core.csv_prefs import CsvPrefs, CsvPreset
from Pytre_Core.format_regional import RegionalFormat
from Pytre_Core.formats import DEFAULT_CSV_ENCODING, CsvFormat
from Pytre_Core.i18n import Language
from Pytre_Core.utils import LOGGER_ROOT_NAME

TRANSLATED_LANGUAGES = [language for language in Language if language is not Language.SYSTEM]


def language_format(language: Language, encoding: str = DEFAULT_CSV_ENCODING) -> CsvFormat:
    """Csv format of `language`, from its profile in i18n.py"""
    profile = language.profile
    return CsvFormat(
        delimiter=profile.csv_delimiter,
        encoding=encoding,
        date_format=profile.csv_date_format,
        decimal_separator=profile.csv_decimal_separator,
    )


@pytest.fixture(autouse=True)
def regional_language(monkeypatch):
    """Makes the language the test gives the one of the system's regional format, the one of the System preset:
    None, a language without a preset, until the test gives one"""

    def set_regional(language: Language | None) -> None:
        monkeypatch.setattr(Language, "from_regional_format", classmethod(lambda _cls: language))

    set_regional(None)
    return set_regional


@pytest.fixture
def regional_format(monkeypatch):
    """Makes the values the test gives those read in the system's regional format: none until the test gives them,
    see tests/unit/conftest.py"""

    def set_values(values: RegionalFormat) -> None:
        monkeypatch.setattr(RegionalFormat, "read", classmethod(lambda _cls: values))

    return set_values


# ================================================================================
# Formats of the presets
# ================================================================================


@pytest.mark.unit
def test_standard_preset_is_the_standard_csv_format():
    assert CsvPrefs().format_of(CsvPreset.STANDARD) == CsvFormat(delimiter=",", date_format="%Y-%m-%d")


@pytest.mark.unit
@pytest.mark.parametrize("language", TRANSLATED_LANGUAGES)
def test_preset_of_a_language_is_its_csv_format(language):
    assert CsvPrefs().format_of(language) == language_format(language)


@pytest.mark.unit
def test_french_and_english_presets():
    csv_prefs = CsvPrefs()

    french, english = csv_prefs.format_of(Language.FR), csv_prefs.format_of(Language.EN)

    assert (french.delimiter, french.decimal_separator, french.date_format) == (";", ",", "%d/%m/%Y")
    assert (english.delimiter, english.decimal_separator, english.date_format) == (",", ".", "%Y-%m-%d")


@pytest.mark.unit
def test_system_preset_takes_the_values_of_the_regional_format(regional_format):
    """Those Excel follows to open a csv file, whatever the language: here a German regional format"""
    regional_format(RegionalFormat(list_separator=";", decimal_separator=",", date_format="%d.%m.%Y"))

    assert CsvPrefs().format_of(CsvPreset.SYSTEM) == CsvFormat(
        delimiter=";", date_format="%d.%m.%Y", decimal_separator=","
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("language", "values", "expected"),
    [
        (Language.FR, RegionalFormat(date_format="%d.%m.%Y"), (";", ",", "%d.%m.%Y")),
        (Language.FR, RegionalFormat(list_separator="\t"), ("\t", ",", "%d/%m/%Y")),
        (Language.EN, RegionalFormat(date_format="%d/%m/%Y"), (",", ".", "%d/%m/%Y")),
        (None, RegionalFormat(list_separator="|", decimal_separator=","), ("|", ",", "%Y-%m-%d")),
    ],
)
def test_system_preset_takes_a_value_not_read_from_the_regional_format_language(
    regional_language, regional_format, language, values, expected
):
    """From the preset of that language, Standard's when it has none"""
    regional_language(language)
    regional_format(values)

    system = CsvPrefs().format_of(CsvPreset.SYSTEM)

    assert (system.delimiter, system.decimal_separator, system.date_format) == expected


@pytest.mark.unit
@pytest.mark.parametrize("language", TRANSLATED_LANGUAGES)
def test_system_preset_without_any_value_read_is_the_one_of_the_regional_format_language(regional_language, language):
    regional_language(language)

    assert CsvPrefs().format_of(CsvPreset.SYSTEM) == language_format(language)


@pytest.mark.unit
def test_system_preset_without_any_value_read_nor_language_is_the_standard_one(regional_language):
    regional_language(None)
    csv_prefs = CsvPrefs()

    assert csv_prefs.format_of(CsvPreset.SYSTEM) == csv_prefs.format_of(CsvPreset.STANDARD)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("language", "values"),
    [
        (Language.EN, RegionalFormat(decimal_separator=",")),  # with English's ',' as field separator
        (Language.FR, RegionalFormat(list_separator=",")),  # with French's ',' as decimal separator
        (Language.FR, RegionalFormat(list_separator='"')),  # with French's '"' as text qualifier
        (None, RegionalFormat(list_separator='"')),  # with Standard's '"' as text qualifier
    ],
)
def test_system_preset_whose_values_dont_go_together_is_the_one_of_the_regional_format_language(
    regional_language, regional_format, language, values
):
    """As a whole, rather than a format no csv file can be written in"""
    regional_language(language)
    regional_format(values)
    csv_prefs = CsvPrefs()

    expected = csv_prefs.format_of(CsvPreset.STANDARD) if language is None else language_format(language)
    assert csv_prefs.format_of(CsvPreset.SYSTEM) == expected


@pytest.mark.unit
def test_system_preset_keeps_the_encoding_of_the_user(regional_format):
    regional_format(RegionalFormat(list_separator=";", decimal_separator=",", date_format="%d.%m.%Y"))
    csv_prefs = CsvPrefs()

    csv_prefs.encoding = "cp1252"

    assert csv_prefs.format_of(CsvPreset.SYSTEM).encoding == "cp1252"


@pytest.mark.unit
def test_system_preset_follows_a_change_of_the_regional_format(regional_language, regional_format):
    """Read each time: a user changing the regional format gets the new one without choosing again"""
    csv_prefs = CsvPrefs()

    regional_language(Language.FR)
    assert csv_prefs.format == language_format(Language.FR)

    regional_language(Language.EN)
    assert csv_prefs.format == language_format(Language.EN)

    regional_format(RegionalFormat(list_separator="|"))
    assert csv_prefs.format.delimiter == "|"


@pytest.mark.unit
def test_custom_preset_is_the_custom_format():
    custom = CsvFormat(delimiter="|", date_format="%d.%m.%Y")

    assert CsvPrefs(custom=custom).format_of(CsvPreset.CUSTOM) == custom


@pytest.mark.unit
@pytest.mark.parametrize("preset", [CsvPreset.SYSTEM, CsvPreset.STANDARD, CsvPreset.CUSTOM, *TRANSLATED_LANGUAGES])
def test_format_is_the_one_of_the_preset_used(preset):
    csv_prefs = CsvPrefs(custom=CsvFormat(delimiter="|"))

    csv_prefs.use_preset(preset)

    assert csv_prefs.format == csv_prefs.format_of(preset)


# ================================================================================
# A new user
# ================================================================================


@pytest.mark.unit
def test_a_new_user_gets_the_system_preset():
    csv_prefs = CsvPrefs()

    assert csv_prefs.preset is CsvPreset.SYSTEM
    assert csv_prefs.encoding == DEFAULT_CSV_ENCODING


@pytest.mark.unit
@pytest.mark.parametrize("language", [*TRANSLATED_LANGUAGES, None])
def test_the_custom_format_of_a_new_user_starts_with_the_values_of_the_system_preset(regional_language, language):
    regional_language(language)
    csv_prefs = CsvPrefs()

    assert csv_prefs.custom == csv_prefs.format_of(CsvPreset.SYSTEM)


# ================================================================================
# Encoding
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize("preset", [CsvPreset.SYSTEM, CsvPreset.STANDARD, CsvPreset.CUSTOM, *TRANSLATED_LANGUAGES])
def test_the_encoding_is_the_same_whatever_the_preset(preset):
    csv_prefs = CsvPrefs()

    csv_prefs.encoding = "cp1252"

    assert csv_prefs.format_of(preset).encoding == "cp1252"


@pytest.mark.unit
def test_the_encoding_is_kept_with_the_custom_values():
    csv_prefs = CsvPrefs(custom=CsvFormat(delimiter="|"))

    csv_prefs.encoding = "latin-1"

    assert csv_prefs.custom == CsvFormat(delimiter="|", encoding="latin-1")


@pytest.mark.unit
def test_the_encoding_comes_from_the_custom_format():
    assert CsvPrefs(custom=CsvFormat(encoding="utf-8")).encoding == "utf-8"


@pytest.mark.unit
@pytest.mark.parametrize("encoding", ["not-a-real-encoding", "", None])
def test_an_unknown_encoding_is_refused_and_the_previous_one_kept(encoding):
    csv_prefs = CsvPrefs()

    with pytest.raises(ValueError, match="Unknown encoding"):
        csv_prefs.encoding = encoding

    assert csv_prefs.encoding == DEFAULT_CSV_ENCODING


# ================================================================================
# Preset used and recent languages
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize("preset", [CsvPreset.SYSTEM, CsvPreset.STANDARD, CsvPreset.CUSTOM, *TRANSLATED_LANGUAGES])
def test_use_preset_makes_it_the_one_used(preset):
    csv_prefs = CsvPrefs()

    csv_prefs.use_preset(preset)

    assert csv_prefs.preset is preset


@pytest.mark.unit
@pytest.mark.parametrize("preset", [Language.SYSTEM, "fr", "standard", None])
def test_use_preset_refuses_what_isnt_a_preset(preset):
    csv_prefs = CsvPrefs(preset=CsvPreset.STANDARD)

    with pytest.raises(TypeError):
        csv_prefs.use_preset(preset)

    assert csv_prefs.preset is CsvPreset.STANDARD


@pytest.mark.unit
def test_csv_preset_system_is_not_the_language_system():
    """Not a StrEnum: both are stored as "system", but a list of presets must never mistake one for the other"""
    assert CsvPreset.SYSTEM != Language.SYSTEM
    assert Language.SYSTEM not in CsvPrefs().ordered_presets_list()


@pytest.mark.unit
def test_a_language_used_moves_to_the_top_of_the_recent_ones():
    csv_prefs = CsvPrefs(recent_languages=[Language.EN])

    csv_prefs.use_preset(Language.FR)
    assert csv_prefs.to_json()["recent_languages"] == ["fr", "en"]

    csv_prefs.use_preset(Language.EN)
    assert csv_prefs.to_json()["recent_languages"] == ["en", "fr"]


@pytest.mark.unit
@pytest.mark.parametrize("preset", [CsvPreset.SYSTEM, CsvPreset.STANDARD, CsvPreset.CUSTOM])
def test_a_preset_other_than_a_language_leaves_the_recent_ones(preset):
    csv_prefs = CsvPrefs(recent_languages=[Language.FR, Language.EN])

    csv_prefs.use_preset(preset)

    assert csv_prefs.to_json()["recent_languages"] == ["fr", "en"]


@pytest.mark.unit
def test_recent_languages_without_duplicates():
    csv_prefs = CsvPrefs(recent_languages=[Language.FR, Language.FR, Language.EN])

    assert csv_prefs.to_json()["recent_languages"] == ["fr", "en"]


@pytest.mark.unit
def test_recent_languages_are_limited(monkeypatch):
    """Only the most recent ones are listed first, the others following by name"""
    many = [Language.FR, Language.EN]
    monkeypatch.setattr("Pytre_Core.csv_prefs._MAX_RECENT_LANG", 1)

    csv_prefs = CsvPrefs(recent_languages=many)
    assert csv_prefs.to_json()["recent_languages"] == ["fr"]

    csv_prefs.use_preset(Language.EN)
    assert csv_prefs.to_json()["recent_languages"] == ["en"]


# ================================================================================
# Presets offered in the lists
# ================================================================================


@pytest.mark.unit
def test_ordered_presets_list_starts_with_system_standard_and_custom():
    assert CsvPrefs().ordered_presets_list()[:3] == [CsvPreset.SYSTEM, CsvPreset.STANDARD, CsvPreset.CUSTOM]


@pytest.mark.unit
def test_ordered_presets_list_offers_every_preset_once():
    presets = CsvPrefs(recent_languages=[Language.FR]).ordered_presets_list()

    assert len(presets) == len(set(presets)) == 3 + len(TRANSLATED_LANGUAGES)


@pytest.mark.unit
def test_ordered_presets_list_gives_the_languages_by_name_without_recent_ones():
    languages = CsvPrefs().ordered_presets_list()[3:]

    assert languages == sorted(TRANSLATED_LANGUAGES, key=lambda language: language.native_name)


@pytest.mark.unit
def test_ordered_presets_list_gives_the_recent_languages_first():
    csv_prefs = CsvPrefs()

    csv_prefs.use_preset(Language.FR)

    assert csv_prefs.ordered_presets_list()[3] is Language.FR


@pytest.mark.unit
@pytest.mark.parametrize(
    ("preset", "expected"),
    [
        (CsvPreset.SYSTEM, "System"),
        (CsvPreset.STANDARD, "Standard"),
        (CsvPreset.CUSTOM, "Custom"),
        (Language.FR, "Français"),
    ],
)
def test_label_of_a_preset(preset, expected):
    assert CsvPrefs.label_of(preset) == expected


@pytest.mark.unit
@pytest.mark.parametrize("language", [*TRANSLATED_LANGUAGES, None])
def test_label_of_system_is_the_same_whatever_the_regional_format(regional_language, regional_format, language):
    """The user knows their regional format: its values show when System is chosen"""
    regional_language(language)
    regional_format(RegionalFormat(list_separator=";", decimal_separator=",", date_format="%d.%m.%Y"))

    assert CsvPrefs.label_of(CsvPreset.SYSTEM) == "System"


@pytest.mark.unit
def test_labels_are_translated(monkeypatch):
    class FrenchTranslator:
        def gettext(self, message: str) -> str:
            return {"Custom": "Personnalisé"}.get(message, message)

    monkeypatch.setattr(i18n, "_translator", FrenchTranslator())

    assert CsvPrefs.label_of(CsvPreset.CUSTOM) == "Personnalisé"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("preset", "expected"),
    [
        (CsvPreset.SYSTEM, "SYS"),
        (CsvPreset.STANDARD, "STD"),
        (CsvPreset.CUSTOM, "CUST"),
        (Language.EN, "EN"),
        (Language.FR, "FR"),
    ],
)
def test_code_of_a_preset(preset, expected):
    assert CsvPrefs.code_of(preset) == expected


@pytest.mark.unit
def test_codes_are_the_same_whatever_the_language_of_the_texts(monkeypatch):
    class TranslatorOfEverything:
        def gettext(self, message: str) -> str:
            return f"translated {message}"

    monkeypatch.setattr(i18n, "_translator", TranslatorOfEverything())

    assert [CsvPrefs.code_of(preset) for preset in (CsvPreset.SYSTEM, CsvPreset.STANDARD, CsvPreset.CUSTOM)] == [
        "SYS",
        "STD",
        "CUST",
    ]


@pytest.mark.unit
def test_every_preset_has_its_own_code():
    presets = CsvPrefs().ordered_presets_list()

    assert len({CsvPrefs.code_of(preset) for preset in presets}) == len(presets)


# ================================================================================
# json
# ================================================================================


@pytest.mark.unit
def test_to_json():
    csv_prefs = CsvPrefs(custom=CsvFormat(delimiter="|"), recent_languages=[Language.EN])
    csv_prefs.use_preset(Language.FR)

    assert csv_prefs.to_json() == {
        "preset": "fr",
        "custom": CsvFormat(delimiter="|").to_dict(),
        "recent_languages": ["fr", "en"],
    }


@pytest.mark.unit
@pytest.mark.parametrize("preset", [CsvPreset.SYSTEM, CsvPreset.STANDARD, CsvPreset.CUSTOM, *TRANSLATED_LANGUAGES])
def test_from_json_gives_back_to_json(preset):
    csv_prefs = CsvPrefs(custom=CsvFormat(delimiter="|", encoding="latin-1"), recent_languages=[Language.EN])
    csv_prefs.use_preset(preset)

    reloaded = CsvPrefs.from_json(csv_prefs.to_json())

    assert reloaded.preset is preset
    assert reloaded.to_json() == csv_prefs.to_json()


@pytest.mark.unit
def test_from_json_of_an_empty_dict_gives_the_defaults():
    assert CsvPrefs.from_json({}).to_json() == CsvPrefs().to_json()


@pytest.mark.unit
@pytest.mark.parametrize("data", ["fr", None, ["system"], 1])
def test_from_json_refuses_what_isnt_a_dict(data):
    with pytest.raises(TypeError):
        CsvPrefs.from_json(data)


@pytest.mark.unit
def test_from_json_with_an_unknown_preset_uses_system_and_keeps_the_rest(caplog):
    custom = CsvFormat(delimiter="|")

    with caplog.at_level(logging.WARNING, logger=LOGGER_ROOT_NAME):
        csv_prefs = CsvPrefs.from_json({"preset": "de", "custom": custom.to_dict()})

    assert csv_prefs.preset is CsvPreset.SYSTEM
    assert csv_prefs.custom == custom
    assert "Unknown csv preset 'de'" in caplog.text


@pytest.mark.unit
@pytest.mark.parametrize("custom", [{"delimiter": ";;"}, "not a dict", {"encoding": "not-a-real-encoding"}])
def test_from_json_with_an_invalid_custom_format_uses_the_system_values_and_keeps_the_rest(caplog, custom):
    with caplog.at_level(logging.WARNING, logger=LOGGER_ROOT_NAME):
        csv_prefs = CsvPrefs.from_json({"preset": "standard", "custom": custom})

    assert csv_prefs.preset is CsvPreset.STANDARD
    assert csv_prefs.custom == csv_prefs.format_of(CsvPreset.SYSTEM)
    assert "Invalid custom csv format" in caplog.text


@pytest.mark.unit
def test_from_json_leaves_out_the_recent_languages_no_longer_translated():
    csv_prefs = CsvPrefs.from_json({"recent_languages": ["de", "fr", 3, "system", "fr", None, "en"]})

    assert csv_prefs.to_json()["recent_languages"] == ["fr", "en"]


# ================================================================================
# REGRESSION TESTS - csv preferences saved before the presets
# ================================================================================

FRENCH_LEGACY = {
    "csv_delimiter": ";",
    "csv_quotechar": '"',
    "csv_encoding": "utf-8-sig",
    "csv_date_format": "%d/%m/%Y",
    "csv_decimal_separator": ",",
}


@pytest.mark.regression
def test_from_legacy_without_any_csv_pref_gives_none():
    assert CsvPrefs.from_legacy({"language": "fr", "cache_days": 10}) is None


@pytest.mark.regression
def test_from_legacy_equal_to_a_language_gives_its_preset():
    csv_prefs = CsvPrefs.from_legacy(FRENCH_LEGACY)

    assert csv_prefs is not None
    assert csv_prefs.preset is Language.FR
    assert csv_prefs.format == language_format(Language.FR)
    assert csv_prefs.to_json()["recent_languages"] == ["fr"]


@pytest.mark.regression
@pytest.mark.parametrize("encoding", ["utf-8-sig", "cp1252"])
def test_from_legacy_equal_to_the_system_preset_gives_it_before_a_language(regional_format, encoding):
    """Like a new user: the format follows the regional format. Here the French one, equal to French's preset."""
    regional_format(RegionalFormat(list_separator=";", decimal_separator=",", date_format="%d/%m/%Y"))

    csv_prefs = CsvPrefs.from_legacy(FRENCH_LEGACY | {"csv_encoding": encoding})

    assert csv_prefs is not None
    assert csv_prefs.preset is CsvPreset.SYSTEM
    assert csv_prefs.format == language_format(Language.FR, encoding=encoding)
    assert csv_prefs.to_json()["recent_languages"] == []


@pytest.mark.regression
def test_from_legacy_unlike_the_system_preset_gives_the_language_it_equals(regional_format):
    regional_format(RegionalFormat(list_separator=",", decimal_separator=".", date_format="%m/%d/%Y"))

    csv_prefs = CsvPrefs.from_legacy(FRENCH_LEGACY)

    assert csv_prefs is not None
    assert csv_prefs.preset is Language.FR


@pytest.mark.regression
def test_from_legacy_keeps_the_values_as_the_custom_format():
    csv_prefs = CsvPrefs.from_legacy(FRENCH_LEGACY)

    assert csv_prefs is not None
    assert csv_prefs.custom == language_format(Language.FR)


@pytest.mark.regression
def test_from_legacy_compares_to_the_languages_encoding_aside():
    """The encoding is not part of a preset: values of French in another encoding are still French's"""
    csv_prefs = CsvPrefs.from_legacy(FRENCH_LEGACY | {"csv_encoding": "cp1252"})

    assert csv_prefs is not None
    assert csv_prefs.preset is Language.FR
    assert csv_prefs.format == language_format(Language.FR, encoding="cp1252")


@pytest.mark.regression
@pytest.mark.parametrize("change", [{"csv_delimiter": "|"}, {"csv_quotechar": "'"}, {"csv_date_format": "%d.%m.%Y"}])
def test_from_legacy_unlike_any_language_gives_the_custom_preset(change):
    csv_prefs = CsvPrefs.from_legacy(FRENCH_LEGACY | change)

    assert csv_prefs is not None
    assert csv_prefs.preset is CsvPreset.CUSTOM
    assert csv_prefs.format == CsvFormat.from_dict({key[4:]: value for key, value in (FRENCH_LEGACY | change).items()})


@pytest.mark.regression
@pytest.mark.parametrize("language", TRANSLATED_LANGUAGES)
def test_from_legacy_gives_a_missing_value_the_one_of_the_active_language(monkeypatch, regional_format, language):
    """The default the value had before the presets. System's values unlike any language's, else English's would
    be System's: Standard's without any value read nor language of the regional format."""
    regional_format(RegionalFormat(list_separator="|"))
    monkeypatch.setattr(i18n, "_active", language)

    csv_prefs = CsvPrefs.from_legacy({"csv_encoding": "utf-8"})

    assert csv_prefs is not None
    assert csv_prefs.preset is language
    assert csv_prefs.custom == language_format(language, encoding="utf-8")


@pytest.mark.regression
def test_from_legacy_reads_the_names_before_their_csv_prefix(monkeypatch):
    monkeypatch.setattr(i18n, "_active", Language.EN)

    csv_prefs = CsvPrefs.from_legacy({"date_format": "%d.%m.%Y", "decimal_separator": ",", "csv_delimiter": ";"})

    assert csv_prefs is not None
    assert (csv_prefs.custom.date_format, csv_prefs.custom.decimal_separator) == ("%d.%m.%Y", ",")


@pytest.mark.regression
def test_from_legacy_prefers_the_names_with_the_csv_prefix():
    csv_prefs = CsvPrefs.from_legacy(FRENCH_LEGACY | {"date_format": "%d.%m.%Y"})

    assert csv_prefs is not None
    assert csv_prefs.custom.date_format == "%d/%m/%Y"


@pytest.mark.regression
@pytest.mark.parametrize("change", [{"csv_delimiter": "'", "csv_quotechar": "'"}, {"csv_encoding": "nope"}])
def test_from_legacy_with_an_invalid_value_gives_the_defaults_of_the_active_language(monkeypatch, caplog, change):
    monkeypatch.setattr(i18n, "_active", Language.FR)

    with caplog.at_level(logging.WARNING, logger=LOGGER_ROOT_NAME):
        csv_prefs = CsvPrefs.from_legacy(FRENCH_LEGACY | {"csv_date_format": "%d.%m.%Y"} | change)

    assert csv_prefs is not None
    assert csv_prefs.custom == language_format(Language.FR)
    assert csv_prefs.preset is Language.FR
    assert "Invalid legacy csv preferences" in caplog.text
