"""
Language of the application's texts. They're written in English in the code and translated by gettext from the
catalogs of res/locales, made with tools/i18n.sh. A text missing from a catalog, or not translated there, shows in
English. Until activate_language() is called every text stays in English.

_(), ngettext() and pgettext() look up the translation each time they're called, so a module can import them before
activate_language(). Never call them while a module loads (a module-level constant would keep the English text): mark
such a text with N_() and translate it with _() where it's used.

An error shown to the user is built by translatable_err(): its text stays in English, as the logs read it, and
translated_msg() gives the translated one to show.

The formats tied to a language (LanguageProfile) are only read through UserPrefs, never directly.
"""

import gettext
import logging
import os
import re
import sys
from dataclasses import dataclass
from enum import StrEnum, unique
from pathlib import Path
from typing import Self

from Pytre_Core.app_folders import get_resources_folder
from Pytre_Core.utils import log as _log

DOMAIN: str = "pytre"  # name of the catalog files: res/locales/<language>/LC_MESSAGES/pytre.mo

_LOCALE_ENV_VARS: tuple[str, ...] = ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG")  # in gettext's lookup order
_REGIONAL_ENV_VARS: tuple[str, ...] = ("LC_ALL", "LC_NUMERIC", "LANG")  # in the C library's lookup order

_WINDOWS_LANG_IDS: dict[int, str] = {0x09: "en", 0x0C: "fr"}  # primary language of a Windows LANGID (its 10 low bits)


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


@dataclass(frozen=True)
class LanguageProfile:
    """Formats of a language: those of the interface, and the defaults of the csv files written"""

    display_date_format: str
    display_decimal_separator: str
    display_thousands_separator: str
    csv_date_format: str
    csv_decimal_separator: str
    csv_delimiter: str

    @classmethod
    def of_code(cls, code: str) -> LanguageProfile | None:
        """Profile of the language of `code`, a value of Language. None for "system", which has none of its own."""
        match code:
            case "en":
                return cls(
                    display_date_format="%Y-%m-%d",
                    display_decimal_separator=".",
                    display_thousands_separator=",",
                    csv_date_format="%Y-%m-%d",
                    csv_decimal_separator=".",
                    csv_delimiter=",",
                )
            case "fr":
                return cls(
                    display_date_format="%d/%m/%Y",
                    display_decimal_separator=",",
                    display_thousands_separator="\u00a0",  # no-break space: never cut a number at a line's end
                    csv_date_format="%d/%m/%Y",
                    csv_decimal_separator=",",
                    csv_delimiter=";",
                )
            case _:
                return None


@unique
class Language(StrEnum):
    """Languages the texts can be shown in, the value is the one stored in the user's preferences.
    Each language other than SYSTEM needs its profile in LanguageProfile.of_code()."""

    SYSTEM = ("system", "")  # the system's language if the texts are translated in it, English otherwise
    EN = ("en", "English")
    FR = ("fr", "Français")

    native_name: str  # written in the language itself, as a list shows it whatever the language, empty for SYSTEM
    _profile: LanguageProfile | None  # the member's own one, None for SYSTEM: read it through `profile`

    def __new__(cls, code: str, native_name: str) -> Self:
        """The member's value is `code` alone, so Language("fr") finds it. The other attributes are set from the rest
        of its tuple."""
        member = str.__new__(cls, code)
        member._value_ = code
        member.native_name = native_name
        member._profile = LanguageProfile.of_code(code)
        return member

    @property
    def profile(self) -> LanguageProfile:
        """Formats of the language, of the system's language for SYSTEM"""
        profile = self.effective()._profile
        assert profile is not None  # every language but SYSTEM has one
        return profile

    def effective(self) -> Language:
        """Language the texts actually show in for this member: for SYSTEM the language detected on the system,
        English if the texts aren't translated in it; the language itself otherwise. Never SYSTEM."""
        if self is not Language.SYSTEM:
            return self
        return Language.from_system() or Language.EN

    @classmethod
    def from_code(cls, code: str) -> Language | None:
        """Language of a locale code as "fr_FR.UTF-8", "fr-FR" or "fr", None if the texts aren't translated in it"""
        prefix = re.split(r"[_.@-]", code.strip(), maxsplit=1)[0].lower()
        if prefix == cls.SYSTEM:
            return None

        try:
            return cls(prefix)
        except ValueError:
            return None

    @classmethod
    def from_system(cls) -> Language | None:
        """Language of the system's interface, None if the texts aren't translated in it.
        Windows: the display language of the user's session. Elsewhere: the locale environment variables."""
        if sys.platform == "win32":
            import ctypes  # Windows only for WinDLL

            lang_id = ctypes.WinDLL("kernel32").GetUserDefaultUILanguage()
            return cls.from_code(_WINDOWS_LANG_IDS.get(lang_id & 0x3FF, ""))

        for var in _LOCALE_ENV_VARS:
            if value := os.environ.get(var, "").strip():
                return cls.from_code(value.split(":")[0])  # LANGUAGE may list several, by preference

        return None

    @classmethod
    def from_regional_format(cls) -> Language | None:
        """Language of the system's regional format, the one Excel follows to read the csv files, None if the texts
        aren't translated in it. It may differ from the language of the interface (from_system()).
        Windows: the user's locale. Elsewhere: the locale environment variables of numbers."""
        if sys.platform == "win32":
            import ctypes  # Windows only for WinDLL

            buffer = ctypes.create_unicode_buffer(85)  # LOCALE_NAME_MAX_LENGTH
            if not ctypes.WinDLL("kernel32").GetUserDefaultLocaleName(buffer, len(buffer)):
                return None
            return cls.from_code(buffer.value)  # e.g. "fr-FR"

        for var in _REGIONAL_ENV_VARS:
            if value := os.environ.get(var, "").strip():
                return cls.from_code(value)

        return None


# ------------------------------------------------------------------------------------------
# State of the module, set by activate_language()
# ------------------------------------------------------------------------------------------
_translator: gettext.NullTranslations = gettext.NullTranslations()  # English until activate_language() is called
_active: Language = Language.EN


# ------------------------------------------------------------------------------------------
# Language of the texts
# ------------------------------------------------------------------------------------------
def locales_folder() -> Path:
    return get_resources_folder() / "locales"


def activate_language(language: Language) -> Language:
    """Makes `language` (the system's one for SYSTEM) the language of the texts and returns it.
    A missing catalog leaves the texts in English."""
    global _translator, _active

    effective = language.effective()
    translator = gettext.translation(DOMAIN, localedir=locales_folder(), languages=[effective.value], fallback=True)
    if effective is not Language.EN and type(translator) is gettext.NullTranslations:
        log(f"No catalog found for '{effective}' in {locales_folder()}, texts will show in English", logging.WARNING)

    _translator, _active = translator, effective
    return effective


def active_language() -> Language:
    """Language of the texts set by the last activate_language(), English before"""
    return _active


# ------------------------------------------------------------------------------------------
# Translation of the texts
# ------------------------------------------------------------------------------------------
def _(message: str) -> str:
    """`message` in the language of the texts"""
    return _translator.gettext(message)


def ngettext(singular: str, plural: str, n: int) -> str:
    """`singular` or `plural` as `n` requires, in the language of the texts"""
    return _translator.ngettext(singular, plural, n)


def pgettext(context: str, message: str) -> str:
    """`message` in the language of the texts, `context` telling it apart from the same English text meaning
    something else"""
    return _translator.pgettext(context, message)


def N_(message: str) -> str:
    """Marks `message` to be extracted to the catalogs without translating it, see the module's docstring"""
    return message


# ------------------------------------------------------------------------------------------
# Errors shown to the user
# ------------------------------------------------------------------------------------------
def translatable_err[E: BaseException](err_type: type[E], msgid: str, /, **values: object) -> E:
    """`err_type` with `msgid`, marked with N_(), its {placeholders} filled with `values`. Its text stays in
    English, as the logs read it: translated_msg() gives the translated one to show."""
    return make_translatable(err_type(msgid.format(**values)), msgid, **values)


def make_translatable[E: BaseException](error: E, msgid: str, /, **values: object) -> E:
    """Gives `error` the text translated_msg() translates, for an error class building its own English text"""
    # setattr: attributes any error type takes, none of them declaring them
    setattr(error, "_translatable_msgid", msgid)
    setattr(error, "_translatable_values", values)
    return error


def translated_msg(error: BaseException) -> str:
    """Text of `error` to show: translated when built by translatable_err() or make_translatable(), its usual text
    otherwise. An error among its values is shown the same way."""
    msgid: str | None = getattr(error, "_translatable_msgid", None)
    if msgid is None:
        return str(error)

    values: dict[str, object] = getattr(error, "_translatable_values", {})
    shown = {key: translated_msg(val) if isinstance(val, BaseException) else val for key, val in values.items()}
    return _(msgid).format(**shown)
