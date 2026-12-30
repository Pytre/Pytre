"""
Tests for Pytre_Core/format_regional.py: the values of the system's regional format the csv files can take
"""

import ctypes
import locale
from datetime import date
from types import SimpleNamespace

import pytest

from Pytre_Core import format_regional
from Pytre_Core.format_regional import (
    _LOCALE_SDECIMAL,
    _LOCALE_SLIST,
    _LOCALE_SSHORTDATE,
    RegionalFormat,
    _WindowsRegional,
)


@pytest.fixture(autouse=True)
def unread_regional_format():
    """Overrides the fixture of every unit test: here RegionalFormat.read() is the real one"""


# ================================================================================
# Windows
# ================================================================================


@pytest.fixture
def windows_locale(monkeypatch):
    """A Windows system whose user locale gives the values the test sets, by LCTYPE: a missing one makes
    GetLocaleInfoEx fail"""
    monkeypatch.setattr(format_regional.sys, "platform", "win32")

    def set_values(values: dict[int, str]) -> None:
        def get_locale_info_ex(locale_name, lc_type: int, buffer, _size: int) -> int:
            assert locale_name is None  # LOCALE_NAME_USER_DEFAULT
            if lc_type not in values:
                return 0
            buffer.value = values[lc_type]
            return len(values[lc_type]) + 1  # characters written with the final NUL

        kernel32 = SimpleNamespace(GetLocaleInfoEx=get_locale_info_ex)
        monkeypatch.setattr(ctypes, "WinDLL", lambda name: kernel32, raising=False)  # missing out of Windows

    return set_values


@pytest.mark.unit
def test_windows_values_of_the_user_locale(windows_locale):
    windows_locale({_LOCALE_SLIST: ";", _LOCALE_SDECIMAL: ",", _LOCALE_SSHORTDATE: "dd.MM.yyyy"})

    assert RegionalFormat.read() == RegionalFormat(list_separator=";", decimal_separator=",", date_format="%d.%m.%Y")


@pytest.mark.unit
def test_windows_value_not_read_is_none(windows_locale):
    windows_locale({_LOCALE_SDECIMAL: ","})

    assert RegionalFormat.read() == RegionalFormat(decimal_separator=",")


@pytest.mark.unit
@pytest.mark.parametrize("separator", ["", ";;", "abc", "\n", "\r"])
def test_windows_separator_not_usable_in_a_csv_file_is_none(windows_locale, separator):
    """Windows takes a list separator of up to 3 characters"""
    windows_locale({_LOCALE_SLIST: separator, _LOCALE_SDECIMAL: separator, _LOCALE_SSHORTDATE: "dd/MM/yyyy"})

    assert RegionalFormat.read() == RegionalFormat(date_format="%d/%m/%Y")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("pattern", "expected", "example"),
    [
        ("dd/MM/yyyy", "%d/%m/%Y", "31/12/2026"),
        ("d.M.yyyy", "%d.%m.%Y", "31.12.2026"),
        ("M/d/yyyy", "%m/%d/%Y", "12/31/2026"),
        ("yyyy-MM-dd", "%Y-%m-%d", "2026-12-31"),
        ("dd/MM/yy", "%d/%m/%Y", "31/12/2026"),
        ("d/M/y", "%d/%m/%Y", "31/12/2026"),
        ("yyyy'年'M'月'd'日'", "%Y年%m月%d日", "2026年12月31日"),
        ("dd%MM%yyyy", "%d%%%m%%%Y", "31%12%2026"),
    ],
)
def test_windows_short_date_as_a_strftime_format_with_the_year_on_4_digits(pattern, expected, example):
    date_format = _WindowsRegional._short_date(pattern)

    assert date_format == expected
    assert date(2026, 12, 31).strftime(expected) == example


@pytest.mark.unit
@pytest.mark.parametrize(
    "pattern",
    ["dd-MMM-yy", "ddd dd/MM/yyyy", "gg yyyy/MM/dd", "dd/MM", "dd/MM/yyyy dd", "dd/MM/yyyy h", "", None],
)
def test_windows_short_date_without_number_equivalent_is_none(pattern):
    """A month or day name, an era, a missing or repeated part"""
    assert _WindowsRegional._short_date(pattern) is None


# ================================================================================
# Linux and other POSIX systems
# ================================================================================

POSIX_LOCALES: dict[str, tuple[str, str]] = {  # locale -> its decimal point and D_FMT, as glibc gives them
    "fr_FR.UTF-8": (",", "%d/%m/%Y"),
    "de_DE.UTF-8": (",", "%d.%m.%Y"),
    "en_US.UTF-8": (".", "%m/%d/%Y"),
    "en_GB.UTF-8": (".", "%d/%m/%y"),
    "ja_JP.UTF-8": (".", "%Y年%m月%d日"),
    "xx_XX.UTF-8": (",", "%a %d %b %Y"),
    "C": (".", "%m/%d/%y"),
    "C.UTF-8": (".", "%m/%d/%y"),
    "POSIX": (".", "%m/%d/%y"),
}


@pytest.fixture
def posix_locale(monkeypatch):
    """A POSIX system whose environment gives the locale the test sets, None for one not installed. Returns the
    locale of each category, "C" until read() sets it."""
    monkeypatch.setattr(format_regional.sys, "platform", "linux")
    current: dict[int, str] = {locale.LC_NUMERIC: "C", locale.LC_TIME: "C"}

    def set_environment(name: str | None) -> dict[int, str]:
        def setlocale(category: int, value: str | None = None) -> str:
            if value == "":
                if name is None:
                    raise locale.Error("unsupported locale setting")
                value = name
            if value is not None:
                current[category] = value
            return current[category]

        monkeypatch.setattr(locale, "setlocale", setlocale)
        monkeypatch.setattr(
            locale, "localeconv", lambda: {"decimal_point": POSIX_LOCALES[current[locale.LC_NUMERIC]][0]}
        )
        monkeypatch.setattr(
            locale, "nl_langinfo", lambda _item: POSIX_LOCALES[current[locale.LC_TIME]][1], raising=False
        )  # missing on Windows, as D_FMT
        monkeypatch.setattr(locale, "D_FMT", getattr(locale, "D_FMT", 0), raising=False)
        return current

    return set_environment


@pytest.mark.unit
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("fr_FR.UTF-8", RegionalFormat(list_separator=";", decimal_separator=",", date_format="%d/%m/%Y")),
        ("de_DE.UTF-8", RegionalFormat(list_separator=";", decimal_separator=",", date_format="%d.%m.%Y")),
        ("en_US.UTF-8", RegionalFormat(list_separator=",", decimal_separator=".", date_format="%m/%d/%Y")),
        ("ja_JP.UTF-8", RegionalFormat(list_separator=",", decimal_separator=".", date_format="%Y年%m月%d日")),
    ],
)
def test_posix_values_of_the_locale_of_the_environment(posix_locale, name, expected):
    posix_locale(name)

    assert RegionalFormat.read() == expected


@pytest.mark.unit
def test_posix_list_separator_is_deduced_from_the_decimal_one(posix_locale):
    """No list separator on POSIX systems: ';' when ',' is the decimal one, as Excel and LibreOffice do"""
    posix_locale("de_DE.UTF-8")
    assert RegionalFormat.read().list_separator == ";"

    posix_locale("en_US.UTF-8")
    assert RegionalFormat.read().list_separator == ","


@pytest.mark.unit
def test_posix_year_on_2_digits_becomes_4(posix_locale):
    posix_locale("en_GB.UTF-8")

    assert RegionalFormat.read().date_format == "%d/%m/%Y"


@pytest.mark.unit
def test_posix_date_without_number_equivalent_is_none(posix_locale):
    posix_locale("xx_XX.UTF-8")

    assert RegionalFormat.read() == RegionalFormat(list_separator=";", decimal_separator=",")


@pytest.mark.unit
@pytest.mark.parametrize("name", ["C", "C.UTF-8", "POSIX"])
def test_posix_locale_without_regional_choice_gives_no_value(posix_locale, name):
    posix_locale(name)

    assert RegionalFormat.read() == RegionalFormat()


@pytest.mark.unit
def test_posix_locale_not_installed_gives_no_value(posix_locale):
    posix_locale(None)

    assert RegionalFormat.read() == RegionalFormat()


@pytest.mark.unit
@pytest.mark.parametrize("name", ["fr_FR.UTF-8", "C.UTF-8", None])
def test_posix_locale_of_the_process_is_set_back(posix_locale, name):
    """setlocale() changes the whole process: the locale before the reading comes back"""
    current = posix_locale(name)

    RegionalFormat.read()

    assert current == {locale.LC_NUMERIC: "C", locale.LC_TIME: "C"}


@pytest.mark.unit
def test_posix_real_reading_leaves_the_locale_of_the_process():
    """On the machine running the tests, whatever its locale"""
    previous = (locale.setlocale(locale.LC_NUMERIC), locale.setlocale(locale.LC_TIME))

    RegionalFormat.read()

    assert (locale.setlocale(locale.LC_NUMERIC), locale.setlocale(locale.LC_TIME)) == previous
