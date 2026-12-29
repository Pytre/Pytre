import json
import logging
import re
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any

from Pytre_Core import i18n
from Pytre_Core.about import AppStage, AppVersion
from Pytre_Core.app_folders import SETTINGS_FILENAME, get_config_folder
from Pytre_Core.csv_prefs import CsvPrefs
from Pytre_Core.formats import CsvFormat, DisplayFormat
from Pytre_Core.i18n import N_, Language, LanguageProfile, translatable_err
from Pytre_Core.utils import log as _log, setup_standalone_logging

DEFAULT_CACHE_DAYS: int = 10

GEOMETRY_PATTERN = re.compile(r"([1-9]\d*)x([1-9]\d*)\+(-?\d+)\+(-?\d+)")  # Tk's "WxH+X+Y", X and Y may be negative


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


def settings_file() -> Path:
    """The user's preferences file: computed on each call, as its folder may change at startup (see
    prepare_user_folders) and is redirected by the tests"""
    return get_config_folder() / SETTINGS_FILENAME


class PrefEnum(Enum):
    """Values are the json names - the matching UserPrefs attribute is '_' + json name"""

    LANGUAGE = "language"
    CSV_PREFS = "csv_prefs"  # CsvPrefs, as a dict in the json
    CSV_PRESETS_SHOWN = "csv_presets_shown"  # list of the csv presets shown in the main window
    CACHE_DAYS = "cache_days"
    SAVE_AS_FOLDER = "save_as_folder"
    LAST_SERVER = "last_server"
    UPDATE_CHECK = "update_check"
    UPDATE_CHANNEL = "update_channel"
    UPDATE_SKIPPED = "update_skipped"
    UPDATE_BLOCKED = "update_blocked"
    UPDATE_BLOCKED_AT = "update_blocked_at"
    WINDOW_REMEMBER = "window_remember"
    WINDOW_GEOMETRY = "window_geometry"
    WINDOW_STATE = "window_state"

    def __init__(self, json_name: str):
        self.json_name: str = json_name
        self.attr_name: str = f"_{json_name}"

    @classmethod
    def from_json_name(cls, json_name: str) -> PrefEnum:
        """Raises KeyError if `json_name` doesn't match any member"""
        for member in cls:
            if member.json_name == json_name:
                return member
        raise KeyError(json_name)


class WindowState(Enum):
    """State of a window, as Tk names it. A minimized window is remembered as a normal one."""

    NORMAL = "normal"
    ZOOMED = "zoomed"


class UserPrefs:
    def __init__(self):
        self.file: Path = settings_file()

        self._language: Language = Language.SYSTEM
        self._csv_prefs: CsvPrefs = CsvPrefs()  # default to system preset
        self._csv_presets_shown: bool = False
        self._cache_days: int = DEFAULT_CACHE_DAYS
        self._save_as_folder: Path = Path.home()
        self._last_server: str = ""

        self._update_check: bool = True
        self._update_channel: AppStage = AppStage.RELEASE
        self._update_skipped: str = ""
        self._update_blocked: str = ""  # version that failed to start, not proposed again for a while
        self._update_blocked_at: date | None = None  # day it failed to start

        self._window_remember: bool = True
        self._window_geometry: str = ""  # empty: the window opens centered
        self._window_state: WindowState = WindowState.NORMAL

        self._cache: dict[str, Any] = {}

        self.load()

    # ------------------------------------------------------------------------------------------
    # Formats: of the active language, of the interface, of the csv files
    # ------------------------------------------------------------------------------------------
    @property
    def language_profile(self) -> LanguageProfile:
        """Formats of the active language, the one applied at startup. The rest of the code reads them only through
        this class."""
        return i18n.active_language().profile

    @property
    def display_format(self) -> DisplayFormat:
        """Formats of the interface, those of the active language"""
        profile = self.language_profile
        return DisplayFormat(
            date_format=profile.display_date_format,
            thousands_separator=profile.display_thousands_separator,
            decimal_separator=profile.display_decimal_separator,
        )

    @property
    def csv_format(self) -> CsvFormat:
        """Format the csv files are written in, the one of the preset chosen"""
        return self._csv_prefs.format

    # ------------------------------------------------------------------------------------------
    # Representation
    # ------------------------------------------------------------------------------------------
    def __repr__(self) -> str:
        return str(self.to_json())

    def __str__(self) -> str:
        return json.dumps(self.to_json(), indent=2, ensure_ascii=False)

    def to_json(self) -> dict:
        update_blocked_at = self._update_blocked_at.isoformat() if self._update_blocked_at else ""
        return {
            PrefEnum.LANGUAGE.json_name: self._language.value,
            PrefEnum.CSV_PREFS.json_name: self._csv_prefs.to_json(),
            PrefEnum.CSV_PRESETS_SHOWN.json_name: self._csv_presets_shown,
            PrefEnum.CACHE_DAYS.json_name: self._cache_days,
            PrefEnum.SAVE_AS_FOLDER.json_name: str(self._save_as_folder),
            PrefEnum.LAST_SERVER.json_name: self._last_server,
            PrefEnum.UPDATE_CHECK.json_name: self._update_check,
            PrefEnum.UPDATE_CHANNEL.json_name: self._update_channel.name,
            PrefEnum.UPDATE_SKIPPED.json_name: self._update_skipped,
            PrefEnum.UPDATE_BLOCKED.json_name: self._update_blocked,
            PrefEnum.UPDATE_BLOCKED_AT.json_name: update_blocked_at,
            PrefEnum.WINDOW_REMEMBER.json_name: self._window_remember,
            PrefEnum.WINDOW_GEOMETRY.json_name: self._window_geometry,
            PrefEnum.WINDOW_STATE.json_name: self._window_state.value,
        }

    # ------------------------------------------------------------------------------------------
    # Get and set a preference
    # ------------------------------------------------------------------------------------------
    def set(self, key: PrefEnum, value: Any, save: bool = True) -> str:
        warning = ""

        if not isinstance(key, PrefEnum):
            raise TypeError(f"'{key}' is not a valid PrefEnum (type: {type(key).__name__})")
        if not hasattr(self, key.attr_name):
            raise AttributeError(f"Missing internal attribute: {key.attr_name}")

        if key is PrefEnum.SAVE_AS_FOLDER:
            self._save_as_folder = Path(value) if value and Path(value).is_dir() else Path.home()
        elif key is PrefEnum.LANGUAGE:
            self._language = Language(value)  # a member or its value, ValueError otherwise
        elif key is PrefEnum.CSV_PREFS:
            # a dict when loaded from the file, TypeError otherwise
            self._csv_prefs = value if isinstance(value, CsvPrefs) else CsvPrefs.from_json(value)
        elif key is PrefEnum.CACHE_DAYS:
            self._cache_days = self.validate_cache_expiration_days(value)
        elif key in (PrefEnum.CSV_PRESETS_SHOWN, PrefEnum.UPDATE_CHECK, PrefEnum.WINDOW_REMEMBER):
            if not isinstance(value, bool):
                raise TypeError(f"Boolean expected for '{key.json_name}': {value!r}")
            setattr(self, key.attr_name, value)
        elif key is PrefEnum.UPDATE_CHANNEL:
            self._update_channel = AppStage.from_value(value)
        elif key in (PrefEnum.UPDATE_SKIPPED, PrefEnum.UPDATE_BLOCKED):
            if value:
                AppVersion.build_from_string(value)  # raises ValueError on an invalid version
            setattr(self, key.attr_name, str(value or ""))
        elif key is PrefEnum.UPDATE_BLOCKED_AT:
            self._update_blocked_at = self.validate_day(value)
        elif key is PrefEnum.WINDOW_GEOMETRY:
            self._window_geometry = self.validate_geometry(value)
        elif key is PrefEnum.WINDOW_STATE:
            self._window_state = WindowState(value)  # a member or its value, ValueError otherwise
        else:
            setattr(self, key.attr_name, value)

        if save and self.to_json() != self._cache:
            self.save()

        return warning

    def get(self, key: PrefEnum, default: Any = None) -> Any:
        if not isinstance(key, PrefEnum):
            raise TypeError(f"'{key}' is not a valid PrefEnum (type: {type(key).__name__})")

        return getattr(self, key.attr_name, default)

    # ------------------------------------------------------------------------------------------
    # Load and save from preferences file
    # ------------------------------------------------------------------------------------------
    @classmethod
    def get_language_from_file(cls) -> Language:
        """Language saved in the preferences, SYSTEM if none or invalid: read alone, as it must be activated before
        the preferences are loaded, so they take the defaults of this language"""
        value = cls._read_file(settings_file()).get(PrefEnum.LANGUAGE.json_name)
        try:
            return Language(value)
        except ValueError:
            return Language.SYSTEM

    def load(self) -> None:
        json_dict = self._read_file(self.file)

        for enum in PrefEnum:
            value = json_dict.get(enum.json_name)
            if value is None:
                continue

            try:
                self.set(enum, value, save=False)
            except (TypeError, ValueError) as e:
                log(f"Invalid value for '{enum.json_name}': {value} ({e})", logging.WARNING)

        if PrefEnum.CSV_PREFS.json_name not in json_dict and (legacy := CsvPrefs.from_legacy(json_dict)):
            self._csv_prefs = legacy  # its former keys are left out of the file when it's next saved

        self._cache = self.to_json()

    @staticmethod
    def _read_file(file: Path) -> dict[str, Any]:
        """Content of the preferences file, its keys in lower case, empty if missing or unreadable"""
        json_dict: dict[str, Any] = {}

        if file.exists():
            try:
                with open(file, encoding="utf-8") as f:
                    json_load: dict[str, Any] = json.load(f)
                    json_dict = {k.lower(): v for k, v in json_load.items()}  # force key to lower case
            except (OSError, json.JSONDecodeError) as e:
                log(f"Error while loading the user preferences: {e}", logging.WARNING)

        return json_dict

    def save(self) -> bool:
        data = self.to_json()
        try:
            if not self.file.parent.exists():
                self.file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.file, mode="w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except (OSError, PermissionError) as e:
            log(f"Error while saving the user preferences: {e}", logging.ERROR)
            return False

        self._cache = data

        return True

    # ------------------------------------------------------------------------------------------
    # Validation of the values
    # ------------------------------------------------------------------------------------------
    @staticmethod
    def validate_cache_expiration_days(days: int | str) -> int:
        """Returns `days` as an int, if not a positive or zero integer raise a ValueError"""
        valid_int = isinstance(days, int) and not isinstance(days, bool) and days >= 0
        if not (valid_int or (isinstance(days, str) and days.isdigit())):
            msg = N_("Invalid days of cache to keep: '{days}' must be a whole number")
            raise translatable_err(ValueError, msg, days=days)

        return int(days)

    @staticmethod
    def validate_geometry(geometry: str) -> str:
        """Returns `geometry`, empty or as Tk gives it: "<width>x<height>+<x>+<y>". If not valid raise a ValueError."""
        if not isinstance(geometry, str) or (geometry and not GEOMETRY_PATTERN.fullmatch(geometry)):
            raise ValueError(f"Invalid window geometry: '{geometry}' must be as '<width>x<height>+<x>+<y>'")

        return geometry

    @staticmethod
    def validate_day(day: date | str | None) -> date | None:
        """Returns `day` as a date, None if empty. A string must be an ISO date "YYYY-MM-DD". Raises ValueError."""
        if not day:
            return None
        if isinstance(day, datetime):
            return day.date()
        if isinstance(day, date):
            return day

        try:
            return date.fromisoformat(day)
        except TypeError, ValueError:
            raise ValueError(f"Invalid day: '{day}' must be a date as 'YYYY-MM-DD'") from None


if __name__ == "__main__":
    setup_standalone_logging()
    user_prefs = UserPrefs()
    print(f"{'=' * 50}\nCurrent user preferences\n{'=' * 50}")
    print(user_prefs)
