"""Format of the csv files the client writes, chosen by the user among presets: the one of the system's regional
format, the standard one, one per language the texts are translated in, or their own custom format"""

import dataclasses
import logging
from collections.abc import Iterable
from enum import Enum
from typing import Any

from Pytre_Core import i18n
from Pytre_Core.format_regional import RegionalFormat
from Pytre_Core.formats import DEFAULT_CSV_ENCODING, CsvFormat
from Pytre_Core.i18n import Language, _
from Pytre_Core.utils import log as _log

_MAX_RECENT_LANG: int = 3  # languages listed first by last use, the others following by name

# json names of the csv preferences before the presets -> the CsvFormat field they fill, the first found winning
_LEGACY_KEYS: dict[str, str] = {
    "csv_delimiter": "delimiter",
    "csv_quotechar": "quotechar",
    "csv_encoding": "encoding",
    "csv_date_format": "date_format",
    "csv_decimal_separator": "decimal_separator",
    "date_format": "date_format",  # names of these two before they were prefixed by csv_
    "decimal_separator": "decimal_separator",
}


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


class CsvPreset(Enum):
    """Presets other than the languages' ones, the value is the one stored in the user's preferences.
    Not a StrEnum: CsvPreset.SYSTEM must not equal Language.SYSTEM."""

    SYSTEM = "system"  # the preset of the system's regional format language, STANDARD's format if it has none
    STANDARD = "standard"
    CUSTOM = "custom"  # the user's own format


class CsvPrefs:
    """The user's choice of csv format: a preset, the values of the custom one kept aside, and the languages chosen,
    the most recent first. The encoding is the custom one whatever the preset. A new user gets the System preset, and
    a custom format starting with its values."""

    def __init__(
        self,
        preset: CsvPreset | Language = CsvPreset.SYSTEM,
        custom: CsvFormat | None = None,
        recent_languages: Iterable[Language] = (),
    ):
        """`custom` None takes the System preset's values"""
        self._preset: CsvPreset | Language = preset  # changed by use_preset() only, to keep the recent languages
        self.custom: CsvFormat = custom if custom is not None else self._system_csv_format()
        self._recent_languages: list[Language] = list(dict.fromkeys(recent_languages))[:_MAX_RECENT_LANG]

    # ------------------------------------------------------------------------------------------
    # Preset used
    # ------------------------------------------------------------------------------------------
    @property
    def preset(self) -> CsvPreset | Language:
        return self._preset

    def use_preset(self, preset: CsvPreset | Language) -> None:
        """Makes `preset` the one the csv files are written in. A language moves to the top of the recent ones."""
        if not isinstance(preset, (CsvPreset, Language)) or preset is Language.SYSTEM:
            raise TypeError(f"CsvPreset or Language other than SYSTEM expected: {preset!r}")

        self._preset = preset
        if isinstance(preset, Language):
            langs = [preset, *(lang for lang in self._recent_languages if lang is not preset)]
            self._recent_languages = langs[:_MAX_RECENT_LANG]

    @property
    def format(self) -> CsvFormat:
        """Format the csv files are written in"""
        return self.format_of(self._preset)

    @property
    def encoding(self) -> str:
        """Encoding of the csv files whatever the preset, kept with Custom's values. Setting an unknown one raises
        ValueError."""
        return self.custom.encoding

    @encoding.setter
    def encoding(self, encoding: str) -> None:
        self.custom = dataclasses.replace(self.custom, encoding=encoding)

    # ------------------------------------------------------------------------------------------
    # Presets offered
    # ------------------------------------------------------------------------------------------
    def format_of(self, preset: CsvPreset | Language) -> CsvFormat:
        """Format of `preset`, the custom values for CUSTOM. Its encoding is always the user's one."""
        if preset is CsvPreset.CUSTOM:
            return self.custom
        elif preset is CsvPreset.STANDARD:
            return self._standard_csv_format(self.encoding)
        elif preset is CsvPreset.SYSTEM:
            return self._system_csv_format(self.encoding)

        return self._language_csv_format(preset, self.encoding)

    def ordered_presets_list(self) -> list[CsvPreset | Language]:
        """Presets as the lists show them: System, Standard and Custom, then the languages chosen the most recently,
        then the others"""
        by_name = sorted(self._languages_with_preset(), key=lambda language: language.native_name)
        others = [language for language in by_name if language not in self._recent_languages]
        return [CsvPreset.SYSTEM, CsvPreset.STANDARD, CsvPreset.CUSTOM, *self._recent_languages, *others]

    @staticmethod
    def code_of(preset: CsvPreset | Language) -> str:
        """Short code of `preset`, the same whatever the language of the texts: a language's code in upper case, SYS,
        STD, or CUST for Custom"""
        if preset is CsvPreset.CUSTOM:
            return "CUST"
        elif preset is CsvPreset.STANDARD:
            return "STD"
        elif preset is CsvPreset.SYSTEM:
            return "SYS"

        return preset.value.upper()

    @staticmethod
    def label_of(preset: CsvPreset | Language) -> str:
        """Label of `preset` in the lists: a language written in itself"""
        if preset is CsvPreset.CUSTOM:
            return _("Custom")
        elif preset is CsvPreset.STANDARD:
            return _("Standard")
        elif preset is CsvPreset.SYSTEM:
            return _("System")

        return preset.native_name

    @staticmethod
    def _languages_with_preset() -> list[Language]:
        """Languages having a preset: those the texts are translated in"""
        return [language for language in Language if language is not Language.SYSTEM]

    @staticmethod
    def _standard_csv_format(encoding: str = DEFAULT_CSV_ENCODING) -> CsvFormat:
        """Format of the Standard preset in `encoding`: CsvFormat's defaults, the same whatever the language"""
        return CsvFormat(encoding=encoding)

    @staticmethod
    def _language_csv_format(language: Language, encoding: str = DEFAULT_CSV_ENCODING) -> CsvFormat:
        """Format of the preset of `language` in `encoding`, from its profile"""
        profile = language.profile
        return CsvFormat(
            delimiter=profile.csv_delimiter,
            encoding=encoding,
            date_format=profile.csv_date_format,
            decimal_separator=profile.csv_decimal_separator,
        )

    @staticmethod
    def _system_csv_format(encoding: str = DEFAULT_CSV_ENCODING) -> CsvFormat:
        """Format of the System preset in `encoding`: the values of the system's regional format, each one missing
        taken from the preset of the language of that format, Standard's if it has none. That preset as a whole if the
        values together don't make a usable format (same field and decimal separators...)."""
        language = Language.from_regional_format()
        if language is None:
            fallback = CsvPrefs._standard_csv_format(encoding)
        else:
            fallback = CsvPrefs._language_csv_format(language, encoding)

        regional = RegionalFormat.read()
        try:
            return dataclasses.replace(
                fallback,
                delimiter=regional.list_separator or fallback.delimiter,
                decimal_separator=regional.decimal_separator or fallback.decimal_separator,
                date_format=regional.date_format or fallback.date_format,
            )
        except ValueError:
            return fallback

    # ------------------------------------------------------------------------------------------
    # Conversion to and from json
    # ------------------------------------------------------------------------------------------
    def to_json(self) -> dict[str, Any]:
        return {
            "preset": self._preset.value,
            "custom": self.custom.to_dict(),
            "recent_languages": [language.value for language in self._recent_languages],
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> CsvPrefs:
        """From to_json()'s dict. An invalid part is logged and left to its default, the others being kept.
        Raises TypeError if `data` isn't a dict."""
        if not isinstance(data, dict):
            raise TypeError(f"Dict expected for the csv preferences: {data!r}")

        preset: CsvPreset | Language = CsvPreset.SYSTEM
        if "preset" in data:
            try:
                preset = cls._parse_preset(data["preset"])
            except ValueError:
                log(f"Unknown csv preset '{data['preset']}', System used", logging.WARNING)

        custom: CsvFormat | None = None
        if "custom" in data:
            try:
                custom = CsvFormat.from_dict(data["custom"])
            except (AttributeError, TypeError, ValueError) as e:
                log(f"Invalid custom csv format, System's values used: {e}", logging.WARNING)

        codes = data.get("recent_languages", [])
        langs = (Language.from_code(code) for code in codes if isinstance(code, str))  # untranslated ones set to None

        return cls(preset, custom, (language for language in langs if language is not None))

    @classmethod
    def from_legacy(cls, data: dict[str, Any]) -> CsvPrefs | None:
        """From the preferences file saved before the presets, None if it has none of the csv ones. Their values
        become the custom format, and the preset is System if they equal its format, else the language whose format
        they equal, CUSTOM if none.
        A missing value takes the active language's one, its default then; all of them if one is invalid."""
        values: dict[str, Any] = {}
        for key, name in _LEGACY_KEYS.items():
            if key in data:
                values.setdefault(name, data[key])
        if not values:
            return None

        defaults_dict = cls._language_csv_format(i18n.active_language()).to_dict()
        try:
            csv_format = CsvFormat.from_dict(defaults_dict | values)
        except (TypeError, ValueError) as e:
            log(f"Invalid legacy csv preferences, active language's defaults used: {e}", logging.WARNING)
            csv_format = CsvFormat.from_dict(defaults_dict)

        csv_prefs = cls(custom=csv_format)
        candidates = (CsvPreset.SYSTEM, *cls._languages_with_preset())
        same = (preset for preset in candidates if csv_prefs.format_of(preset) == csv_format)
        csv_prefs.use_preset(next(same, CsvPreset.CUSTOM))

        return csv_prefs

    @staticmethod
    def _parse_preset(value: str) -> CsvPreset | Language:
        """Preset stored as `value`, ValueError if none"""
        try:
            return CsvPreset(value)  # "system" is CsvPreset.SYSTEM, never Language.SYSTEM
        except ValueError:
            return Language(value)
