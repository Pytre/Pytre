"""
Tests for Pytre_Core/i18n.py - languages, detection of the system's one, activation and translation of the texts.
The catalogs shipped with the application are checked by test_i18n_catalogs.py.
"""

import ctypes
import gettext
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po

from Pytre_Core import i18n
from Pytre_Core.i18n import (
    N_,
    Language,
    LanguageProfile,
    _,
    activate_language,
    active_language,
    make_translatable,
    ngettext,
    pgettext,
    translatable_err,
    translated_msg,
)
from Pytre_Core.utils import LOGGER_ROOT_NAME

LOCALE_ENV_VARS = ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LC_NUMERIC", "LANG")

TEST_PO = r"""
msgid ""
msgstr ""
"Language: fr\n"
"Plural-Forms: nplurals=2; plural=(n > 1);\n"
"Content-Type: text/plain; charset=utf-8\n"

msgid "Cancel"
msgstr "Annuler"

msgid "{n} file"
msgid_plural "{n} files"
msgstr[0] "{n} fichier"
msgstr[1] "{n} fichiers"

msgctxt "menu"
msgid "Open"
msgstr "Ouvrir..."

msgid "Open"
msgstr "Ouvert"

msgid "Missing {name}"
msgstr "{name} manquant"

msgid "Failed: {error}"
msgstr "Échec : {error}"
"""


# ================================================================================
# Fixtures
# ================================================================================


@pytest.fixture(autouse=True)
def restore_active_language(monkeypatch):
    """activate_language() changes the state of the module: each test gets back the one it started with"""
    monkeypatch.setattr(i18n, "_translator", i18n._translator)
    monkeypatch.setattr(i18n, "_active", i18n._active)


@pytest.fixture
def linux_locale(monkeypatch):
    """A Linux system without any locale variable: each test sets the ones it needs"""
    monkeypatch.setattr(i18n.sys, "platform", "linux")
    for var in LOCALE_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


@pytest.fixture
def windows_ui_language(monkeypatch):
    """A Windows system whose session's display language is the LANGID the test sets"""
    monkeypatch.setattr(i18n.sys, "platform", "win32")

    def set_lang_id(lang_id: int) -> None:
        kernel32 = SimpleNamespace(GetUserDefaultUILanguage=lambda: lang_id)
        monkeypatch.setattr(ctypes, "WinDLL", lambda name: kernel32, raising=False)  # missing out of Windows

    return set_lang_id


@pytest.fixture
def windows_locales(monkeypatch):
    """A Windows system whose session's display language (LANGID) and regional format (locale name, "" when
    GetUserDefaultLocaleName fails) are the ones the test sets"""
    monkeypatch.setattr(i18n.sys, "platform", "win32")

    def set_locales(lang_id: int, locale_name: str) -> None:
        def get_user_default_locale_name(buffer, _size: int) -> int:
            buffer.value = locale_name
            return len(locale_name) + 1 if locale_name else 0  # characters written with the final NUL, 0 on failure

        kernel32 = SimpleNamespace(
            GetUserDefaultUILanguage=lambda: lang_id, GetUserDefaultLocaleName=get_user_default_locale_name
        )
        monkeypatch.setattr(ctypes, "WinDLL", lambda name: kernel32, raising=False)  # missing out of Windows

    return set_locales


@pytest.fixture
def test_locales(tmp_path, monkeypatch) -> Path:
    """A French catalog of a few texts (TEST_PO) in place of the application's ones"""
    mo_file = tmp_path / "fr" / "LC_MESSAGES" / f"{i18n.DOMAIN}.mo"
    mo_file.parent.mkdir(parents=True)
    catalog = read_po(TEST_PO.splitlines(keepends=True))
    with open(mo_file, "wb") as f:
        write_mo(f, catalog)

    monkeypatch.setattr(i18n, "locales_folder", lambda: tmp_path)
    return tmp_path


# ================================================================================
# Language
# ================================================================================


@pytest.mark.unit
def test_language_value_is_its_code_alone():
    """The value stored in the preferences: found back by Language(), written as is to json"""
    assert Language("fr") is Language.FR
    assert Language.FR.value == "fr"
    assert f"{Language.FR}" == "fr"
    assert json.dumps({"language": Language.FR}) == '{"language": "fr"}'


@pytest.mark.unit
def test_language_native_names():
    assert Language.EN.native_name == "English"
    assert Language.FR.native_name == "Français"
    assert Language.SYSTEM.native_name == ""


@pytest.mark.unit
@pytest.mark.parametrize("language", [lang for lang in Language if lang is not Language.SYSTEM])
def test_every_language_but_system_has_its_profile(language):
    """A language added without its profile in LanguageProfile.of_code() would fail here, not at runtime"""
    assert language._profile is not None
    assert language.profile is language._profile


@pytest.mark.unit
def test_system_has_no_profile_of_its_own():
    assert LanguageProfile.of_code("system") is None
    assert Language.SYSTEM._profile is None


@pytest.mark.unit
def test_language_profiles():
    assert Language.EN.profile == LanguageProfile(
        display_date_format="%Y-%m-%d", display_decimal_separator=".", display_thousands_separator=",",
        csv_date_format="%Y-%m-%d", csv_decimal_separator=".", csv_delimiter=",",
    )  # fmt: skip
    assert Language.FR.profile == LanguageProfile(
        display_date_format="%d/%m/%Y", display_decimal_separator=",", display_thousands_separator="\u00a0",
        csv_date_format="%d/%m/%Y", csv_decimal_separator=",", csv_delimiter=";",
    )  # fmt: skip


@pytest.mark.unit
@pytest.mark.parametrize(
    "code, expected",
    [
        ("fr", Language.FR),
        ("FR", Language.FR),
        ("fr_FR.UTF-8", Language.FR),
        ("fr-CA", Language.FR),
        ("fr_FR@euro", Language.FR),
        (" fr_BE ", Language.FR),
        ("en_US.UTF-8", Language.EN),
        ("de_DE.UTF-8", None),
        ("C", None),
        ("POSIX", None),
        ("", None),
    ],
)
def test_language_from_code(code, expected):
    """None for a language the texts aren't translated in: the caller chooses what it falls back to"""
    assert Language.from_code(code) is expected


@pytest.mark.unit
def test_language_from_code_never_gives_system():
    """A locale code "system" would otherwise make SYSTEM.effective() look the system up again and again"""
    assert Language.from_code("system") is None


# ================================================================================
# Language.from_system
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(
    "env, expected",
    [
        ({}, None),
        ({"LANG": "fr_FR.UTF-8"}, Language.FR),
        ({"LANG": "de_DE.UTF-8"}, None),
        ({"LANG": "en_US.UTF-8", "LC_NUMERIC": "fr_FR.UTF-8"}, Language.EN),  # not the language of the texts
        ({"LANG": "en_US.UTF-8", "LC_MESSAGES": "fr_FR.UTF-8"}, Language.FR),
        ({"LC_MESSAGES": "en_US.UTF-8", "LC_ALL": "fr_FR.UTF-8"}, Language.FR),
        ({"LC_ALL": "en_US.UTF-8", "LANGUAGE": "fr"}, Language.FR),
        ({"LANGUAGE": "fr:en", "LANG": "en_US.UTF-8"}, Language.FR),
        ({"LANGUAGE": "", "LANG": "fr_FR.UTF-8"}, Language.FR),
    ],
)
def test_language_from_system_reads_the_locale_variables_in_gettext_order(linux_locale, env, expected):
    """LANGUAGE first, as gettext reads them: an empty variable is skipped, the first of a list wins"""
    for var, value in env.items():
        linux_locale.setenv(var, value)

    assert Language.from_system() is expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "lang_id, expected",
    [
        (0x040C, Language.FR),  # fr-FR
        (0x0C0C, Language.FR),  # fr-CA
        (0x080C, Language.FR),  # fr-BE
        (0x0409, Language.EN),  # en-US
        (0x0809, Language.EN),  # en-GB
        (0x0407, None),  # de-DE
    ],
)
def test_language_from_system_reads_the_display_language_on_windows(
    windows_ui_language, monkeypatch, lang_id, expected
):
    """The primary language only (10 low bits of the LANGID), whatever the country. The locale variables are
    ignored: they may be set to anything by a tool, the session's display language is the user's choice."""
    windows_ui_language(lang_id)
    monkeypatch.setenv("LANG", "en_US.UTF-8" if expected is Language.FR else "fr_FR.UTF-8")

    assert Language.from_system() is expected


@pytest.mark.unit
def test_effective_language_of_system_is_the_detected_one(linux_locale):
    linux_locale.setenv("LANG", "fr_FR.UTF-8")

    assert Language.SYSTEM.effective() is Language.FR
    assert Language.SYSTEM.profile is Language.FR.profile


@pytest.mark.unit
@pytest.mark.parametrize("lang", ["de_DE.UTF-8", "C", ""])
def test_effective_language_of_system_is_english_when_the_detected_one_isnt_translated(linux_locale, lang):
    linux_locale.setenv("LANG", lang)

    assert Language.SYSTEM.effective() is Language.EN


@pytest.mark.unit
@pytest.mark.parametrize("language", [Language.EN, Language.FR])
def test_effective_language_of_a_language_is_itself(linux_locale, language):
    linux_locale.setenv("LANG", "de_DE.UTF-8")

    assert language.effective() is language


# ================================================================================
# Language.from_regional_format
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(
    "env, expected",
    [
        ({}, None),
        ({"LANG": "fr_FR.UTF-8"}, Language.FR),
        ({"LANG": "de_DE.UTF-8"}, None),
        ({"LANG": "C"}, None),
        ({"LANG": "en_US.UTF-8", "LC_NUMERIC": "fr_FR.UTF-8"}, Language.FR),
        ({"LC_NUMERIC": "en_US.UTF-8", "LC_ALL": "fr_FR.UTF-8"}, Language.FR),
        ({"LC_NUMERIC": "", "LANG": "fr_FR.UTF-8"}, Language.FR),
        ({"LANG": "en_US.UTF-8", "LC_MESSAGES": "fr_FR.UTF-8"}, Language.EN),
        ({"LANG": "en_US.UTF-8", "LANGUAGE": "fr"}, Language.EN),
    ],
)
def test_language_from_regional_format_reads_the_locale_variables_of_numbers(linux_locale, env, expected):
    """LC_ALL, then LC_NUMERIC, then LANG, as the C library reads them for numbers: the decimal separator decides
    the csv format a spreadsheet expects. LANGUAGE and LC_MESSAGES, the language of the texts, are ignored."""
    for var, value in env.items():
        linux_locale.setenv(var, value)

    assert Language.from_regional_format() is expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "locale_name, expected",
    [("fr-FR", Language.FR), ("fr-CA", Language.FR), ("en-US", Language.EN), ("de-DE", None), ("", None)],
)
def test_language_from_regional_format_reads_the_user_locale_on_windows(
    windows_locales, monkeypatch, locale_name, expected
):
    """The locale name of the user's regional format, "" when it can't be read. The locale variables are ignored."""
    windows_locales(0x0409, locale_name)
    monkeypatch.setenv("LANG", "en_US.UTF-8" if expected is Language.FR else "fr_FR.UTF-8")

    assert Language.from_regional_format() is expected


@pytest.mark.unit
def test_regional_format_and_display_language_may_differ_on_windows(windows_locales):
    """An English Windows used with a French regional format: texts in English, csv files as Excel reads them"""
    windows_locales(0x0409, "fr-FR")

    assert Language.from_system() is Language.EN
    assert Language.from_regional_format() is Language.FR


# ================================================================================
# activate_language
# ================================================================================


@pytest.mark.unit
def test_texts_are_in_english_before_any_activation():
    assert active_language() is Language.EN
    assert _("Cancel") == "Cancel"


@pytest.mark.unit
def test_activated_language_translates_the_texts(test_locales):
    assert activate_language(Language.FR) is Language.FR

    assert active_language() is Language.FR
    assert _("Cancel") == "Annuler"


@pytest.mark.unit
def test_text_missing_from_the_catalog_stays_in_english(test_locales):
    activate_language(Language.FR)

    assert _("Not translated") == "Not translated"


@pytest.mark.unit
def test_activating_system_activates_the_detected_language(test_locales, linux_locale):
    linux_locale.setenv("LANG", "fr_FR.UTF-8")

    assert activate_language(Language.SYSTEM) is Language.FR

    assert active_language() is Language.FR
    assert _("Cancel") == "Annuler"


@pytest.mark.unit
def test_activating_english_after_french_shows_english_again(test_locales):
    activate_language(Language.FR)

    assert activate_language(Language.EN) is Language.EN

    assert active_language() is Language.EN
    assert _("Cancel") == "Cancel"


@pytest.mark.unit
def test_missing_catalog_leaves_the_texts_in_english_with_a_warning(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(i18n, "locales_folder", lambda: tmp_path)

    with caplog.at_level(logging.WARNING, logger=LOGGER_ROOT_NAME):
        assert activate_language(Language.FR) is Language.FR

    assert active_language() is Language.FR  # the formats of the language still apply
    assert type(i18n._translator) is gettext.NullTranslations
    assert _("Cancel") == "Cancel"
    assert any("No catalog found for 'fr'" in record.message for record in caplog.records)


@pytest.mark.unit
def test_english_needs_no_catalog(tmp_path, monkeypatch, caplog):
    """The texts are written in English: no warning for its missing catalog"""
    monkeypatch.setattr(i18n, "locales_folder", lambda: tmp_path)

    with caplog.at_level(logging.WARNING, logger=LOGGER_ROOT_NAME):
        activate_language(Language.EN)

    assert [record.message for record in caplog.records if record.levelno >= logging.WARNING] == []


# ================================================================================
# Translation of the texts
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize("n, expected", [(0, "{n} fichier"), (1, "{n} fichier"), (2, "{n} fichiers")])
def test_ngettext_follows_the_plural_forms_of_the_catalog(test_locales, n, expected):
    """Two forms in French, 0 taking the singular"""
    activate_language(Language.FR)

    assert ngettext("{n} file", "{n} files", n) == expected


@pytest.mark.unit
@pytest.mark.parametrize("n, expected", [(0, "{n} files"), (1, "{n} file"), (2, "{n} files")])
def test_ngettext_in_english_takes_the_plural_for_zero(n, expected):
    assert ngettext("{n} file", "{n} files", n) == expected


@pytest.mark.unit
def test_pgettext_tells_apart_a_text_by_its_context(test_locales):
    activate_language(Language.FR)

    assert pgettext("menu", "Open") == "Ouvrir..."
    assert _("Open") == "Ouvert"


@pytest.mark.unit
def test_n_marks_a_text_without_translating_it(test_locales):
    """For a module-level constant: translated with _() where it's used, once the language is activated"""
    label = N_("Cancel")
    activate_language(Language.FR)

    assert label == "Cancel"
    assert _(label) == "Annuler"


@pytest.mark.unit
def test_translation_functions_follow_a_later_activation(test_locales):
    """Imported before activate_language(), as every module does: they look the translation up on each call"""
    translate = i18n._
    activate_language(Language.FR)

    assert translate("Cancel") == "Annuler"


# ================================================================================
# Errors shown to the user
# ================================================================================


class _BuildsItsOwnText(ValueError):
    """An error class building its own English text, as DbNotOpenedError does"""

    def __init__(self, name: str) -> None:
        msgid = N_("Missing {name}")
        super().__init__(msgid.format(name=name))
        make_translatable(self, msgid, name=name)


@pytest.mark.unit
def test_translatable_err_gives_the_type_asked_with_its_english_text(test_locales):
    """Its text is the one the logs read: in English whatever the language"""
    activate_language(Language.FR)

    error = translatable_err(LookupError, N_("Missing {name}"), name="url")

    assert type(error) is LookupError
    assert str(error) == "Missing url"


@pytest.mark.unit
def test_translatable_err_takes_a_value_named_error():
    """`err_type` and `msgid` are positional only: {error} is a placeholder like any other"""
    error = translatable_err(ValueError, N_("Failed: {error}"), error="disk full")

    assert str(error) == "Failed: disk full"


@pytest.mark.unit
def test_translated_msg_translates_a_translatable_error(test_locales):
    error = translatable_err(ValueError, N_("Missing {name}"), name="url")
    activate_language(Language.FR)

    assert translated_msg(error) == "url manquant"


@pytest.mark.unit
def test_translated_msg_is_english_without_an_activated_language():
    error = translatable_err(ValueError, N_("Missing {name}"), name="url")

    assert translated_msg(error) == "Missing url"


@pytest.mark.unit
def test_translated_msg_translates_an_error_among_the_values(test_locales):
    """The cause is shown in the same language as the message holding it, the log reading both in English"""
    cause = translatable_err(ValueError, N_("Missing {name}"), name="url")
    error = translatable_err(RuntimeError, N_("Failed: {error}"), error=cause)
    activate_language(Language.FR)

    assert str(error) == "Failed: Missing url"
    assert translated_msg(error) == "Échec : url manquant"


@pytest.mark.unit
def test_translated_msg_keeps_the_text_of_a_value_error_not_translatable(test_locales):
    """E.g. an OSError of the system: its own text, the message around it translated"""
    error = translatable_err(RuntimeError, N_("Failed: {error}"), error=OSError("disk full"))
    activate_language(Language.FR)

    assert translated_msg(error) == "Échec : disk full"


@pytest.mark.unit
def test_translated_msg_of_any_other_error_is_its_text(test_locales):
    activate_language(Language.FR)

    assert translated_msg(ValueError("Missing url")) == "Missing url"


@pytest.mark.unit
def test_make_translatable_for_an_error_class_building_its_own_text(test_locales):
    error = _BuildsItsOwnText("url")
    activate_language(Language.FR)

    assert str(error) == "Missing url"
    assert translated_msg(error) == "url manquant"


@pytest.mark.unit
def test_make_translatable_returns_the_error_it_was_given():
    """So that it can be raised at once: raise make_translatable(OSError(errno, msgid), msgid)"""
    error = OSError(5, "Missing url")

    assert make_translatable(error, N_("Missing {name}"), name="url") is error
