"""Values of the system's regional format the csv files can take, those Excel follows to open a csv file: the list
separator, the decimal separator and the short date format"""

from __future__ import annotations

import locale
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass

# GetLocaleInfoEx: the user's locale, with the values changed by hand in the regional settings
_LOCALE_NAME_USER_DEFAULT = None
_LOCALE_SLIST = 0x0C
_LOCALE_SDECIMAL = 0x0E
_LOCALE_SSHORTDATE = 0x1F
_LOCALE_MAX_CHARS = 80  # LOCALE_SSHORTDATE, the longest of the three, is limited to 80 characters

_WINDOWS_DATE_TOKENS = re.compile(r"'[^']*'|d+|M+|y+|g+|[A-Za-z]|.", re.DOTALL)  # quoted literal, letters, other
_WINDOWS_DATE_CODES: dict[str, str] = {"d": "%d", "dd": "%d", "M": "%m", "MM": "%m"}  # any run of y gives %Y

_POSIX_LOCALES_WITHOUT_REGION = ("C", "POSIX")  # and C.UTF-8 and the like: no regional choice of the user


def _single_char(value: str | None) -> str | None:
    """`value` if usable as a separator of a csv file: a single character, not a line break"""
    return value if value is not None and len(value) == 1 and value not in "\r\n" else None


def _numeric_date_format(date_format: str) -> str | None:
    """`date_format` if it has the day, the month and the year on 4 digits once each and no other directive"""
    directives = re.findall(r"%.", date_format)
    return date_format if sorted(d for d in directives if d != "%%") == ["%Y", "%d", "%m"] else None


@dataclass(frozen=True)
class RegionalFormat:
    """The system's regional values, each None if it couldn't be read or used"""

    list_separator: str | None = None
    decimal_separator: str | None = None
    date_format: str | None = None  # strftime format with the day, the month and the year on 4 digits

    @classmethod
    def read(cls) -> RegionalFormat:
        """Windows: the user's locale, values changed by hand included. Elsewhere: the locale of the environment, the
        list separator deduced from the decimal one (no such setting there)."""
        if sys.platform == "win32":
            return _WindowsRegional._read()
        return _PosixRegional._read()


class _WindowsRegional:
    """Reading of the regional format on Windows"""

    @classmethod
    def _read(cls) -> RegionalFormat:
        return RegionalFormat(
            list_separator=_single_char(cls._value(_LOCALE_SLIST)),
            decimal_separator=_single_char(cls._value(_LOCALE_SDECIMAL)),
            date_format=cls._short_date(cls._value(_LOCALE_SSHORTDATE)),
        )

    @staticmethod
    def _value(lc_type: int) -> str | None:
        """Value of `lc_type` for the user's locale, None if GetLocaleInfoEx fails"""
        import ctypes  # Windows only for WinDLL

        if sys.platform != "win32":
            raise RuntimeError("Reading the Windows regional format on another platform is not possible")

        buffer = ctypes.create_unicode_buffer(_LOCALE_MAX_CHARS)
        if not ctypes.WinDLL("kernel32").GetLocaleInfoEx(_LOCALE_NAME_USER_DEFAULT, lc_type, buffer, len(buffer)):
            return None
        return buffer.value

    @staticmethod
    def _short_date(pattern: str | None) -> str | None:
        """`pattern`, a Windows short date such as dd/MM/yyyy, as a strftime format with the year on 4 digits. None for
        a part with no number equivalent (month or day name, era)."""
        if not pattern:
            return None

        parts: list[str] = []
        for token in _WINDOWS_DATE_TOKENS.findall(pattern):
            if token.startswith("'"):
                parts.append(token[1:-1].replace("%", "%%"))
            elif token[0] == "y":
                parts.append("%Y")
            elif token in _WINDOWS_DATE_CODES:
                parts.append(_WINDOWS_DATE_CODES[token])
            elif token.isalpha():
                return None
            else:
                parts.append(token.replace("%", "%%"))
        return _numeric_date_format("".join(parts))


class _PosixRegional:
    """Reading of the regional format on Linux and Posix system"""

    @classmethod
    def _read(cls) -> RegionalFormat:
        if sys.platform == "win32":
            raise RuntimeError("Reading the POSIX regional format on Windows is not possible")

        decimal = _single_char(cls._value(locale.LC_NUMERIC, lambda: locale.localeconv()["decimal_point"]))
        date_format = cls._value(locale.LC_TIME, lambda: locale.nl_langinfo(locale.D_FMT))
        return RegionalFormat(
            list_separator=None if decimal is None else (";" if decimal == "," else ","),
            decimal_separator=decimal,
            date_format=_numeric_date_format(date_format.replace("%y", "%Y")) if date_format else None,
        )

    @staticmethod
    def _value(category: int, read: Callable[[], str]) -> str | None:
        """`read()` with `category` set to the locale of the environment, then set back: None if that locale is missing
        or has no regional choice (C, POSIX)"""
        previous = locale.setlocale(category)
        try:
            name = locale.setlocale(category, "")
        except locale.Error:
            return None
        try:
            if name.split(".")[0] in _POSIX_LOCALES_WITHOUT_REGION:
                return None
            return read() or None
        finally:
            locale.setlocale(category, previous)
