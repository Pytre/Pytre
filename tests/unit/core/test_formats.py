"""
Tests for Pytre_Core/formats.py: the formats of the values in the interface (DisplayFormat) and in the csv files
(CsvFormat)
"""

import dataclasses
from datetime import date
from decimal import Decimal

import pytest

from Pytre_Core import i18n
from Pytre_Core.formats import DEFAULT_CSV_ENCODING, DEFAULT_CSV_QUOTECHAR, CsvFormat, DisplayFormat
from Pytre_Core.i18n import Language

TRANSLATED_LANGUAGES = [language for language in Language if language is not Language.SYSTEM]


# ================================================================================
# DisplayFormat
# ================================================================================


@pytest.mark.unit
def test_display_format_defaults_are_those_of_english_without_thousands_separator():
    """Fixed defaults, whatever the active language: the real formats always come from UserPrefs"""
    display_format = DisplayFormat()

    assert display_format.date_format == Language.EN.profile.display_date_format
    assert display_format.decimal_separator == Language.EN.profile.display_decimal_separator
    assert display_format.thousands_separator == ""


@pytest.mark.unit
@pytest.mark.parametrize("decimal_separator", [".", ",", "'"])
def test_display_format_without_thousands_separator_takes_any_decimal_separator(decimal_separator):
    """As a client sends it without one, from before the thousands separator: none can't clash with the decimal one"""
    data = {"date_format": "%d/%m/%Y", "decimal_separator": decimal_separator}

    assert DisplayFormat(**data).thousands_separator == ""


@pytest.mark.unit
def test_display_format_datetime_format_adds_the_time_to_the_date():
    assert DisplayFormat(date_format="%d/%m/%Y").datetime_format == "%d/%m/%Y %H:%M:%S"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("date_format", "expected"),
    [
        ("%d/%m/%Y", ("%d/%m/%y", "%d%m%y", "%d/%m/%Y", "%d%m%Y")),
        ("%Y-%m-%d", ("%y-%m-%d", "%y%m%d", "%Y-%m-%d", "%Y%m%d")),
        ("%d/%m/%y", ("%d/%m/%y", "%d%m%y", "%d/%m/%Y", "%d%m%Y")),  # a 4-digit year typed is accepted too
        ("%d%m%Y", ("%d%m%y", "%d%m%Y")),  # without separators: no duplicates
    ],
)
def test_date_input_formats_keep_the_order_of_the_display_format(date_format, expected):
    """The year on 2 digits always comes first: without separators, a 4-digit year could take digits of the day or
    month (251225 read as 2/5/1225), see test_converter.py"""
    assert DisplayFormat(date_format=date_format).date_input_formats == expected


@pytest.mark.unit
def test_datetime_input_formats_add_the_time_to_each_date_input_format():
    display_format = DisplayFormat(date_format="%d/%m/%Y")

    expected = tuple(f"{fmt} %H:%M:%S" for fmt in display_format.date_input_formats)
    assert display_format.datetime_input_formats == expected


@pytest.mark.unit
def test_display_format_to_dict():
    display_format = DisplayFormat(date_format="%d/%m/%Y", thousands_separator="'", decimal_separator=",")

    expected = {"date_format": "%d/%m/%Y", "decimal_separator": ",", "thousands_separator": "'"}
    assert display_format.to_dict() == expected


@pytest.mark.unit
def test_display_format_to_dict_leaves_out_an_empty_thousands_separator():
    """Clients older than the thousands separator rebuild the format with DisplayFormat(**data): the one they sent,
    without it, comes back from a remote as they sent it"""
    sent_by_an_older_client = {"date_format": "%d/%m/%Y", "decimal_separator": ","}

    assert DisplayFormat(**sent_by_an_older_client).to_dict() == sent_by_an_older_client


@pytest.mark.unit
@pytest.mark.parametrize("thousands_separator", ["", " "])
def test_display_format_from_dict_gives_back_to_dict(thousands_separator):
    display_format = DisplayFormat(thousands_separator=thousands_separator, decimal_separator=",")

    assert DisplayFormat.from_dict(display_format.to_dict()) == display_format


@pytest.mark.unit
def test_display_format_from_dict_gives_its_default_to_a_missing_value():
    assert DisplayFormat.from_dict({"date_format": "%d/%m/%Y"}) == DisplayFormat(date_format="%d/%m/%Y")


@pytest.mark.unit
def test_display_format_from_dict_ignores_an_unknown_key():
    """A format sent by a later version may hold more"""
    data = {"date_format": "%d/%m/%Y", "decimal_separator": ",", "grouping": "3"}

    assert DisplayFormat.from_dict(data) == DisplayFormat(date_format="%d/%m/%Y", decimal_separator=",")


@pytest.mark.unit
@pytest.mark.parametrize(
    "data",
    [
        {"date_format": "%d/%m"},
        {"decimal_separator": ",,"},
        {"thousands_separator": ",,"},
        {"thousands_separator": ",", "decimal_separator": ","},
    ],
)
def test_display_format_from_dict_rejects_an_unusable_value(data):
    with pytest.raises(ValueError):
        DisplayFormat.from_dict(data)


@pytest.mark.unit
def test_display_format_is_frozen():
    display_format = DisplayFormat()

    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(display_format, "date_format", "%Y-%m-%d")


@pytest.mark.unit
@pytest.mark.parametrize("date_format", ["%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%m/%d/%Y"])
def test_validate_date_format_valid(date_format):
    assert DisplayFormat.validate_date_format(date_format) is True


@pytest.mark.unit
@pytest.mark.parametrize(
    "date_format",
    [
        "not-a-date",  # no usable directive
        "%m/%Y",  # missing day
        "%d/%m",  # missing year
        "yyyy-MM-dd",  # not a strftime format
        "",
        None,
    ],
)
def test_validate_date_format_invalid_raises_error(date_format):
    with pytest.raises(ValueError, match="Invalid date format"):
        DisplayFormat.validate_date_format(date_format)


@pytest.mark.unit
@pytest.mark.parametrize("decimal_separator", [",", ".", "'"])
def test_display_format_accepts_a_decimal_separator_of_a_single_character(decimal_separator):
    assert DisplayFormat(decimal_separator=decimal_separator).decimal_separator == decimal_separator


@pytest.mark.unit
@pytest.mark.parametrize("decimal_separator", ["", ",,", "\n", None, 1])
def test_display_format_rejects_an_invalid_decimal_separator(decimal_separator):
    with pytest.raises(ValueError, match="Invalid decimal separator"):
        DisplayFormat(decimal_separator=decimal_separator)


@pytest.mark.unit
@pytest.mark.parametrize("thousands_separator", ["", ",", "'", "\u00a0", "\u202f", "\u2007"])
def test_display_format_accepts_a_thousands_separator_of_a_single_character_or_none(thousands_separator):
    display_format = DisplayFormat(thousands_separator=thousands_separator, decimal_separator=".")

    assert display_format.thousands_separator == thousands_separator


@pytest.mark.unit
@pytest.mark.parametrize("thousands_separator", [" ", "\t", "\u2009"], ids=["space", "tab", "thin space"])
def test_display_format_makes_a_breakable_space_as_thousands_separator_a_no_break_one(thousands_separator):
    """A number shown in a text area or a message is never cut at the end of a line"""
    display_format = DisplayFormat(thousands_separator=thousands_separator, decimal_separator=",")

    assert display_format.thousands_separator == "\u00a0"
    assert display_format.number_to_str(12345) == "12\u00a0345"


@pytest.mark.unit
def test_display_format_with_a_space_as_thousands_separator_still_gives_back_to_dict():
    """The no-break space is the value kept: the format sent then rebuilt is the same"""
    display_format = DisplayFormat(thousands_separator=" ", decimal_separator=",")

    assert DisplayFormat.from_dict(display_format.to_dict()) == display_format


@pytest.mark.unit
@pytest.mark.parametrize("language", [lang for lang in Language if lang is not Language.SYSTEM])
def test_no_language_cuts_a_number_at_the_end_of_a_line(language):
    """The format of every language, as UserPrefs builds it: its thousands separator is never a breakable space"""
    profile = language.profile
    display_format = DisplayFormat(
        thousands_separator=profile.display_thousands_separator, decimal_separator=profile.display_decimal_separator
    )

    separator = display_format.thousands_separator
    assert not separator.isspace() or separator in "\u00a0\u202f\u2007"


@pytest.mark.unit
@pytest.mark.parametrize("thousands_separator", [",,", "  ", "\n", "\r", 1, None])
def test_display_format_rejects_an_invalid_thousands_separator(thousands_separator):
    """A line break or two spaces are refused, not made a no-break space"""
    with pytest.raises(ValueError, match="Invalid thousands separator"):
        DisplayFormat(thousands_separator=thousands_separator)


@pytest.mark.unit
@pytest.mark.parametrize("separator", [",", ".", "'"])
def test_display_format_rejects_the_same_thousands_and_decimal_separators(separator):
    """A number would be read both ways"""
    with pytest.raises(ValueError, match="can't be identical"):
        DisplayFormat(thousands_separator=separator, decimal_separator=separator)


@pytest.mark.unit
def test_validate_separators():
    assert DisplayFormat.validate_separators(" ", ",") is True
    assert DisplayFormat.validate_separators("", ",") is True
    with pytest.raises(ValueError, match="can't be identical"):
        DisplayFormat.validate_separators(",", ",")


@pytest.mark.unit
def test_display_format_rejects_invalid_values_on_creation():
    with pytest.raises(ValueError, match="Invalid date format"):
        DisplayFormat(date_format="%d/%m")
    with pytest.raises(ValueError, match="Invalid decimal separator"):
        DisplayFormat(decimal_separator=",,")


# ================================================================================
# DisplayFormat - number_to_str
# ================================================================================

NBSP = "\u00a0"  # the French thousands separator: a number is never cut at the end of a line
FRENCH_DISPLAY = DisplayFormat(date_format="%d/%m/%Y", thousands_separator=NBSP, decimal_separator=",")
ENGLISH_DISPLAY = DisplayFormat(thousands_separator=",", decimal_separator=".")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("display_format", "value", "expected"),
    [
        (FRENCH_DISPLAY, 1234567, f"1{NBSP}234{NBSP}567"),
        (ENGLISH_DISPLAY, 1234567, "1,234,567"),
        (FRENCH_DISPLAY, 999, "999"),
        (FRENCH_DISPLAY, 0, "0"),
        (FRENCH_DISPLAY, -12345, f"-12{NBSP}345"),
        (FRENCH_DISPLAY, 1234.5, f"1{NBSP}234,5"),
        (ENGLISH_DISPLAY, 1234.5, "1,234.5"),
        (FRENCH_DISPLAY, Decimal("1234567.125"), f"1{NBSP}234{NBSP}567,125"),
        (DisplayFormat(thousands_separator="'", decimal_separator="."), 12345.5, "12'345.5"),
    ],
)
def test_number_to_str_uses_the_separators_of_the_format(display_format, value, expected):
    assert display_format.number_to_str(value) == expected


@pytest.mark.unit
def test_number_to_str_without_thousands_separator_doesnt_group_the_digits():
    assert DisplayFormat(decimal_separator=",").number_to_str(1234567.5) == "1234567,5"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("value", "decimals", "expected"),
    [(1234.5, 2, f"1{NBSP}234,50"), (1234.567, 1, f"1{NBSP}234,6"), (10, 2, "10,00"), (1234.5, 0, f"1{NBSP}234")],
)
def test_number_to_str_with_a_number_of_decimals(value, decimals, expected):
    assert FRENCH_DISPLAY.number_to_str(value, decimals) == expected


# ================================================================================
# CsvFormat - validations
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize("value", [";", "|", "\t", " ", "'"])
def test_csv_format_accepts_a_delimiter_of_a_single_character(value):
    assert CsvFormat(delimiter=value).delimiter == value


@pytest.mark.unit
@pytest.mark.parametrize("value", ["", ";;", "\n", "\r", None, 1])
def test_csv_format_rejects_an_invalid_delimiter(value):
    with pytest.raises(ValueError, match="Invalid CSV delimiter"):
        CsvFormat(delimiter=value)


@pytest.mark.unit
@pytest.mark.parametrize("value", ["", '""', "\n", "\r", None, 1])
def test_csv_format_rejects_an_invalid_text_qualifier(value):
    with pytest.raises(ValueError, match="Invalid CSV text qualifier"):
        CsvFormat(quotechar=value)


@pytest.mark.unit
@pytest.mark.parametrize("value", ["", ",,", "\n", None])
def test_csv_format_rejects_an_invalid_decimal_separator(value):
    with pytest.raises(ValueError, match="Invalid decimal separator"):
        CsvFormat(decimal_separator=value)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("delimiter", "quotechar"), [(";", '"'), ("|", "'"), ('"', "'"), ("\t", '"'), (" ", '"'), (",", ";")]
)
def test_validate_csv_dialect_valid(delimiter, quotechar):
    assert CsvFormat.validate_dialect(delimiter, quotechar) is True


@pytest.mark.unit
@pytest.mark.parametrize(
    ("delimiter", "quotechar"),
    [
        (";", ";"),  # the same character
        ("'", "'"),
        ("\n", '"'),  # a line break
        ("\r", '"'),
        (";", "\r"),
        (";", "\n"),
        (";;", '"'),  # more than one character
        (";", '""'),
        ("", '"'),  # none
        (";", ""),
        (None, '"'),  # not a text
        (";", 1),
    ],
)
def test_validate_csv_dialect_invalid_raises_error(delimiter, quotechar):
    with pytest.raises(ValueError, match="can't be used together"):
        CsvFormat.validate_dialect(delimiter, quotechar)


@pytest.mark.unit
@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "latin-1", "cp1252"])
def test_validate_csv_encoding_valid(encoding):
    assert CsvFormat.validate_encoding(encoding) is True


@pytest.mark.unit
@pytest.mark.parametrize("encoding", ["not-a-real-encoding", "", None])
def test_validate_csv_encoding_invalid_raises_error(encoding):
    with pytest.raises(ValueError, match="Unknown encoding"):
        CsvFormat.validate_encoding(encoding)


# ================================================================================
# CsvFormat
# ================================================================================


@pytest.mark.unit
def test_csv_format_defaults_are_the_standard_ones():
    """The csv standard's separator and quote character (RFC 4180), ISO dates, '.' as the decimal separator and
    UTF-8 with its BOM: the same whatever the language"""
    assert CsvFormat() == CsvFormat(
        delimiter=",",
        quotechar=DEFAULT_CSV_QUOTECHAR,
        encoding=DEFAULT_CSV_ENCODING,
        date_format="%Y-%m-%d",
        decimal_separator=".",
    )
    assert (DEFAULT_CSV_QUOTECHAR, DEFAULT_CSV_ENCODING) == ('"', "utf-8-sig")


@pytest.mark.unit
def test_csv_format_datetime_format_adds_the_time_to_the_date():
    assert CsvFormat(date_format="%d/%m/%Y").datetime_format == "%d/%m/%Y %H:%M:%S"


@pytest.mark.unit
@pytest.mark.parametrize(
    "kwargs",
    [
        {"delimiter": "'", "quotechar": "'"},  # same character
        {"delimiter": "\n"},
        {"delimiter": ";;"},
        {"quotechar": ";;"},
        {"quotechar": ""},
        {"encoding": "not-a-real-encoding"},
        {"date_format": "%d/%m"},
        {"decimal_separator": ",,"},
    ],
)
def test_csv_format_rejects_unusable_values_on_creation(kwargs):
    with pytest.raises(ValueError):
        CsvFormat(**kwargs)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"delimiter": ";;"}, "Invalid CSV delimiter"),
        ({"delimiter": "\n"}, "Invalid CSV delimiter"),
        ({"quotechar": ""}, "Invalid CSV text qualifier"),
    ],
)
def test_csv_format_tells_which_character_is_invalid_on_its_own(kwargs, error):
    """Rather than blame the delimiter and quote character together, with a message of Python left untranslated"""
    with pytest.raises(ValueError, match=error):
        CsvFormat(**kwargs)


@pytest.mark.unit
def test_csv_format_tells_when_both_characters_cant_be_used_together():
    with pytest.raises(ValueError, match="can't be used together"):
        CsvFormat(delimiter="'", quotechar="'")


@pytest.mark.unit
@pytest.mark.parametrize("separator", [",", ";", "."])
def test_csv_format_rejects_the_same_field_and_decimal_separators(separator):
    """Each decimal number would be quoted, read as text by a spreadsheet"""
    with pytest.raises(ValueError, match=r"field separator .* and decimal separator .* can't be identical"):
        CsvFormat(delimiter=separator, decimal_separator=separator)


@pytest.mark.unit
def test_csv_validate_separators():
    assert CsvFormat.validate_separators(";", ",") is True
    with pytest.raises(ValueError):
        CsvFormat.validate_separators(",", ",")


@pytest.mark.unit
def test_csv_format_is_frozen():
    csv_format = CsvFormat()

    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(csv_format, "delimiter", "|")


@pytest.mark.unit
@pytest.mark.parametrize("language", TRANSLATED_LANGUAGES)
def test_csv_values_of_every_language_make_a_usable_csv_format(language):
    """Checks the profiles in i18n.py, which can't build a CsvFormat itself"""
    profile = language.profile

    CsvFormat(
        delimiter=profile.csv_delimiter,
        date_format=profile.csv_date_format,
        decimal_separator=profile.csv_decimal_separator,
    )


# ================================================================================
# CsvFormat - describe
# ================================================================================


@pytest.mark.unit
def test_csv_format_describe_gives_one_value_per_line_without_quotes():
    year = date.today().year

    assert CsvFormat().describe() == (
        f"Date: %Y-%m-%d (e.g. {year}-12-31)\n"
        "Decimal separator: .\n"
        "Field separator: ,\n"
        'Text qualifier: "\n'
        "Encoding: utf-8-sig"
    )


@pytest.mark.unit
def test_csv_format_describe_shows_the_date_on_the_31st_of_december_in_the_format():
    """A day above 12 shows the order of the day and the month"""
    description = CsvFormat(date_format="%d/%m/%Y").describe()

    assert f"Date: %d/%m/%Y (e.g. 31/12/{date.today().year})" in description.splitlines()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("delimiter", "shown"),
    [("\t", "Tab"), (" ", "Space"), ("\u00a0", "U+00A0"), ("\u202f", "U+202F"), (";", ";")],
)
def test_csv_format_describe_names_a_blank_character(delimiter, shown):
    """Without quotes, a blank character would be invisible"""
    description = CsvFormat(delimiter=delimiter).describe()

    assert f"Field separator: {shown}" in description.splitlines()


@pytest.mark.unit
def test_csv_format_describe_is_translated(monkeypatch):
    class FrenchTranslator:
        def gettext(self, message: str) -> str:
            translations = {
                "Tab": "Tabulation",
                "Date: {date_format} (e.g. {date_example})\nDecimal separator: {decimal}\nField separator: {delimiter}"
                "\nText qualifier: {quotechar}\nEncoding: {encoding}": "Date : {date_format} (ex. : {date_example})\n"
                "Séparateur décimal : {decimal}\nSéparateur de champs : {delimiter}\n"
                "Identificateur de texte : {quotechar}\nEncodage : {encoding}",
            }
            return translations.get(message, message)

    monkeypatch.setattr(i18n, "_translator", FrenchTranslator())
    description = CsvFormat(delimiter="\t", date_format="%d/%m/%Y", decimal_separator=",").describe()

    assert description.splitlines() == [
        f"Date : %d/%m/%Y (ex. : 31/12/{date.today().year})",
        "Séparateur décimal : ,",
        "Séparateur de champs : Tabulation",
        'Identificateur de texte : "',
        "Encodage : utf-8-sig",
    ]


# ================================================================================
# CsvFormat - to_dict / from_dict
# ================================================================================


@pytest.mark.unit
def test_csv_format_to_dict_and_back():
    csv_format = CsvFormat(
        delimiter="|", quotechar="'", encoding="latin-1", date_format="%d.%m.%Y", decimal_separator=","
    )

    assert csv_format.to_dict() == {
        "delimiter": "|",
        "quotechar": "'",
        "encoding": "latin-1",
        "date_format": "%d.%m.%Y",
        "decimal_separator": ",",
    }
    assert CsvFormat.from_dict(csv_format.to_dict()) == csv_format


@pytest.mark.unit
def test_csv_format_to_dict_has_every_field():
    assert set(CsvFormat().to_dict()) == {field.name for field in dataclasses.fields(CsvFormat)}


@pytest.mark.unit
def test_csv_format_from_dict_gives_its_default_to_a_missing_value():
    assert CsvFormat.from_dict({"delimiter": ";"}) == CsvFormat(delimiter=";")


@pytest.mark.unit
def test_csv_format_from_dict_ignores_an_unknown_key():
    """A file written by a later version may hold more"""
    assert CsvFormat.from_dict({"delimiter": ";", "line_terminator": "\n"}) == CsvFormat(delimiter=";")


@pytest.mark.unit
@pytest.mark.parametrize("data", [{"delimiter": ";;"}, {"encoding": 8}, {"date_format": None}])
def test_csv_format_from_dict_rejects_an_unusable_value(data):
    with pytest.raises(ValueError):
        CsvFormat.from_dict(data)
