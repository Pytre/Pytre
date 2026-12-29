"""Formats of the values: as typed and shown in the interface, and as written in the csv files of the query results"""

import codecs
import csv
import io
import re
import warnings
from dataclasses import dataclass
from datetime import date, datetime

from Pytre_Core.i18n import N_, Language, _, translatable_err

NBSP: str = "\u00a0"  # default no-break space
NO_BREAK_SPACES: str = "\u00a0\u202f\u2007"  # no-break, narrow no-break and figure spaces

TIME_FORMAT: str = "%H:%M:%S"  # the same in every language, following the date

DEFAULT_CSV_QUOTECHAR: str = '"'  # the same in every language: the csv standard's one (RFC 4180)
DEFAULT_CSV_ENCODING: str = "utf-8-sig"  # the same in every language: its BOM tells Excel the file is in UTF-8

INVALID_DECIMAL: str = N_("Invalid decimal separator: '{value}' must be a single character and not a line break")
INVALID_THOUSANDS: str = N_("Invalid thousands separator: '{value}' must be a single character and not a line break")
INVALID_DELIMITER: str = N_("Invalid CSV delimiter: '{value}' must be a single character and not a line break")
INVALID_QUOTECHAR: str = N_("Invalid CSV text qualifier: '{value}' must be a single character and not a line break")


def _validate_single_char(value: str, msgid_on_error: str) -> bool:
    """Checks `value` is a single character other than a line break, if not raise a ValueError with `msgid_on_error`,
    marked with N_() and taking the value as {value}"""
    if not isinstance(value, str) or len(value) != 1 or value in "\r\n":
        raise translatable_err(ValueError, msgid_on_error, value=value)

    return True


@dataclass(frozen=True)
class DisplayFormat:
    """How an user types and reads values in the interface: used to parse and render query parameters, and to show
    dates. English's date format and decimal separator by default, without thousands separator.
    A breakable space as the thousands separator becomes a no-break one: a displayed number must never be cut.
    Raises ValueError if a format is invalid."""

    date_format: str = Language.EN.profile.display_date_format
    thousands_separator: str = ""  # any other default could raise a ValueError if it matches decimal_separator
    decimal_separator: str = Language.EN.profile.display_decimal_separator

    def __post_init__(self) -> None:
        # validate thousands separator before a breakable space is changed into a no-break one
        if self.thousands_separator != "":  # can be set to none
            _validate_single_char(self.thousands_separator, INVALID_THOUSANDS)
            if self.thousands_separator.isspace() and self.thousands_separator not in NO_BREAK_SPACES:
                object.__setattr__(self, "thousands_separator", NBSP)

        # other validations
        self.validate_date_format(self.date_format)
        _validate_single_char(self.decimal_separator, INVALID_DECIMAL)
        self.validate_separators(self.thousands_separator, self.decimal_separator)

    @property
    def datetime_format(self) -> str:
        return f"{self.date_format} {TIME_FORMAT}"

    @property
    def date_input_formats(self) -> tuple[str, ...]:
        """Formats a date may be typed in: with or without the separators, with the year on 2 or 4 digits. Always the
        day, month and year in the order of the display format, so a date typed in another order is refused rather
        than read wrong. The year on 2 digits is tried first: without separators, a 4-digit year could take digits
        of the day or month (251225 read as 2/5/1225)."""
        short_year = self.date_format.replace("%Y", "%y")
        directives_only = "".join(re.findall(r"%[A-Za-z]", short_year))
        formats = (short_year, directives_only)
        with_long_year = (fmt.replace("%y", "%Y") for fmt in formats)
        return tuple(dict.fromkeys((*formats, *with_long_year)))  # without duplicates, in this order

    @property
    def datetime_input_formats(self) -> tuple[str, ...]:
        """Formats a date and time may be typed in, see date_input_formats"""
        return tuple(f"{fmt} {TIME_FORMAT}" for fmt in self.date_input_formats)

    @staticmethod
    def validate_date_format(date_format: str) -> bool:
        """if not valid raise a ValueError"""
        invalid = N_("Invalid date format: '{format}'")
        if not isinstance(date_format, str) or not date_format:
            raise translatable_err(ValueError, invalid, format=date_format)

        test_date = datetime(2001, 2, 3)  # day as a valid month value and avoid strptime's defaults values (1/1/1900)

        try:
            formatted = test_date.strftime(date_format)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)  # a format without a year is refused below:
                parsed = datetime.strptime(formatted, date_format)  # no need for Python's warning
            if parsed.date() != test_date.date():
                raise ValueError(f"Invalid date format: '{date_format}' does not round-trip")
        except ValueError as e:
            raise translatable_err(ValueError, invalid, format=date_format) from e

        return True

    @staticmethod
    def validate_separators(thousands: str, decimal: str) -> bool:
        """Checks thousands and decimal separators are usable together, if not raise a ValueError"""
        if thousands == decimal:
            msg = N_("The thousands '{thousands}' and decimal '{decimal}' separators can't be identical")
            raise translatable_err(ValueError, msg, thousands=thousands, decimal=decimal)

        return True

    def number_to_str(self, value: int | float, nb_of_decimals: int | None = None) -> str:
        """`value` with thousands and decimal separators of the format.
        `nb_of_decimals` limits how many decimals are displayed."""
        as_text = f"{value:_}" if nb_of_decimals is None else f"{value:_.{nb_of_decimals}f}"
        return as_text.translate(str.maketrans({"_": self.thousands_separator, ".": self.decimal_separator}))

    def to_dict(self) -> dict[str, str]:
        """The thousands separator only when there is one. Older clients rebuild the format with
        DisplayFormat(**data), which refuses an unknown key: a remote sends the format back with to_dict()
        and mustn't add the key for its empty default."""
        data = {"date_format": self.date_format, "decimal_separator": self.decimal_separator}
        if self.thousands_separator:
            data["thousands_separator"] = self.thousands_separator
        return data

    @classmethod
    def from_dict(cls, data: dict[str, str]) -> DisplayFormat:
        """From to_dict()'s dict, a missing value taking its default, an unknown key ignored. Raises ValueError if a
        value isn't usable."""
        fields = ("date_format", "thousands_separator", "decimal_separator")
        return cls(**{field: value for field, value in data.items() if field in fields})


@dataclass(frozen=True)
class CsvFormat:
    """How query results are written to a csv file, dates and numbers included: for the spreadsheet reading it,
    independently of the interface. Standard values by default, the same in every language.
    Raises ValueError if not usable."""

    delimiter: str = ","  # the csv standard's one by default (RFC 4180)
    quotechar: str = DEFAULT_CSV_QUOTECHAR
    encoding: str = DEFAULT_CSV_ENCODING
    date_format: str = "%Y-%m-%d"  # ISO 8601
    decimal_separator: str = "."

    def __post_init__(self) -> None:
        _validate_single_char(self.delimiter, INVALID_DELIMITER)
        _validate_single_char(self.quotechar, INVALID_QUOTECHAR)
        self.validate_dialect(self.delimiter, self.quotechar)
        self.validate_encoding(self.encoding)
        self.validate_date_format(self.date_format)
        _validate_single_char(self.decimal_separator, INVALID_DECIMAL)
        self.validate_separators(self.delimiter, self.decimal_separator)

    @property
    def datetime_format(self) -> str:
        return f"{self.date_format} {TIME_FORMAT}"

    @staticmethod
    def validate_separators(delimiter: str, decimal: str) -> bool:
        """Checks the field and decimal separators differ, if not raise a ValueError: each decimal number would be
        quoted, read as text by a spreadsheet"""
        if delimiter == decimal:
            msg = N_("The CSV field separator '{delimiter}' and decimal separator '{decimal}' can't be identical")
            raise translatable_err(ValueError, msg, delimiter=delimiter, decimal=decimal)

        return True

    def describe(self) -> str:
        """The values of the format for the user, one per line: the date as an example, the 31st of December so the
        order of the day and the month shows"""
        date_example = date.today().replace(month=12, day=31)
        char_names: dict[str, str] = {"\t": N_("Tab"), " ": N_("Space")}  # blank characters a message names

        def _visible_char(char: str) -> str:
            """`char` as a message shows it: a named blank one by its name, another blank one by its code point"""
            if name := char_names.get(char):
                return _(name)
            return f"U+{ord(char):04X}" if char.isspace() else char

        return _(
            "Date: {date_format} (e.g. {date_example})\n"
            "Decimal separator: {decimal}\n"
            "Field separator: {delimiter}\n"
            "Text qualifier: {quotechar}\n"
            "Encoding: {encoding}"
        ).format(
            date_format=self.date_format,
            date_example=date_example.strftime(self.date_format),
            decimal=_visible_char(self.decimal_separator),
            delimiter=_visible_char(self.delimiter),
            quotechar=_visible_char(self.quotechar),
            encoding=self.encoding,
        )

    @staticmethod
    def validate_date_format(date_format: str) -> bool:
        """if not valid raise a ValueError, same rules as the interface's one"""
        return DisplayFormat.validate_date_format(date_format)

    @staticmethod
    def validate_encoding(encoding: str) -> bool:
        """if not valid raise a ValueError"""
        try:
            codecs.lookup(encoding)
        except (LookupError, TypeError) as e:
            raise translatable_err(ValueError, N_("Unknown encoding: '{encoding}'"), encoding=encoding) from e

        return True

    @staticmethod
    def validate_dialect(delimiter: str, quotechar: str) -> bool:
        """Checks delimiter and quote character are usable together, if not raise a ValueError"""
        try:
            csv.writer(io.StringIO(), delimiter=delimiter, quotechar=quotechar, quoting=csv.QUOTE_MINIMAL)
        except (TypeError, ValueError) as e:
            msg = N_(
                "The CSV field separator '{delimiter}' and text qualifier '{quotechar}' can't be used together:"
                " {error}"
            )
            raise translatable_err(ValueError, msg, delimiter=delimiter, quotechar=quotechar, error=e) from e

        return True

    def to_dict(self) -> dict[str, str]:
        return {
            "delimiter": self.delimiter,
            "quotechar": self.quotechar,
            "encoding": self.encoding,
            "date_format": self.date_format,
            "decimal_separator": self.decimal_separator,
        }

    @classmethod
    def from_dict(cls, data: dict[str, str]) -> CsvFormat:
        """From to_dict()'s dict, a missing value taking its default, an unknown key ignored. Raises ValueError if a
        value isn't usable."""
        fields = ("delimiter", "quotechar", "encoding", "date_format", "decimal_separator")
        return cls(**{field: value for field, value in data.items() if field in fields})
