from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from Pytre_Core.i18n import N_, translatable_err
from Pytre_Core.user_prefs import CsvFormat, DisplayFormat

DATE_CMD_FORMAT: str = "%Y-%m-%d"  # date in the SQL command
DATETIME_CMD_FORMAT: str = "%Y-%m-%d %H:%M:%S"  # datetime in the SQL command

_EXAMPLE_DATETIME: datetime = datetime(2025, 12, 31, 23, 59, 59)  # for expected format: day can't be read as a month

DECIMAL_TYPES: tuple[str, ...] = ("decimal", "numeric", "float", "real", "money", "smallmoney")


class ParamConverter:
    """Converts a query parameter between the text its user types and reads, in `display_format`, and its value in
    the SQL command"""

    def __init__(self, display_format: DisplayFormat):
        self.display_format: DisplayFormat = display_format

        self._to_cmd = _ToCmd(display_format)
        self._to_display = _ToDisplay(display_format)

    def to_cmd(self, type_name: str, string_to_convert: str, type_args=None) -> str | int:
        return self._to_cmd.transform(type_name, string_to_convert, type_args)

    def to_display(self, type_name: str, value_to_convert: str | int) -> str:
        return self._to_display.transform(type_name, value_to_convert)


class ResultConverter:
    """Converts a value of a query's result to the text written in the csv file, in `csv_format`"""

    def __init__(self, csv_format: CsvFormat):
        self.csv_format: CsvFormat = csv_format

        self._from_result = _FromResult(csv_format)

    def from_result(self, value) -> str:
        return self._from_result.transform(value)


class _ToCmd:
    def __init__(self, display_format: DisplayFormat):
        self.display_format: DisplayFormat = display_format
        self.func_dict: dict = self._func_dict()

    def transform(self, type_name: str, string_to_convert: str, type_args=None) -> str | int:
        if string_to_convert == "":
            return self._convert_to_null_value(type_name)

        if self.func_dict.get(type_name):
            if type_args:
                return self.func_dict[type_name](string_to_convert, type_args)
            else:
                return self.func_dict[type_name](string_to_convert)

        return string_to_convert

    def _func_dict(self) -> dict:
        return {
            "bit": self._str_to_bit,
            "int": self._str_to_int,
            "decimal": self._str_to_numeric,
            "numeric": self._str_to_numeric,
            "money": self._str_to_unchecked_decimal,
            "smallmoney": self._str_to_unchecked_decimal,
            "float": self._str_to_unchecked_decimal,
            "real": self._str_to_unchecked_decimal,
            "date": self._str_to_date,
            "datetime": self._str_to_datetime,
            "nchar": self._str_tochar,
            "char": self._str_tochar,
            "varchar": self._str_to_nvarchar,
            "nvarchar": self._str_to_nvarchar,
            "text": self._str_to_nvarchar,
            "ntext": self._str_to_nvarchar,
        }

    def _str_to_bit(self, string_to_convert: str) -> int:
        try:
            value = int(string_to_convert)
        except ValueError:
            raise translatable_err(ValueError, N_("{value} is not a valid integer"), value=string_to_convert) from None

        if value not in [0, 1]:
            raise translatable_err(ValueError, N_("Wrong value, {value} can only be 0 or 1"), value=string_to_convert)

        return value

    def _str_to_int(self, string_to_convert: str) -> int:
        try:
            value = int(string_to_convert)
        except ValueError:
            raise translatable_err(ValueError, N_("{value} is not a valid integer"), value=string_to_convert) from None

        return value

    def _str_to_numeric(self, string_to_convert: str, type_args: list[str] | None = None) -> str:
        """decimal(precision, scale) or numeric(precision, scale): checked only when declared"""
        if not type_args:
            return self._str_to_decimal(string_to_convert)

        precision = int(type_args[0])
        scale = int(type_args[1]) if len(type_args) > 1 else 0
        return self._str_to_decimal(string_to_convert, precision=precision, scale=scale)

    def _str_to_unchecked_decimal(self, string_to_convert: str, _type_args: list[str] | None = None) -> str:
        """float(n), real, money, smallmoney: no size to check, `_type_args` being the mantissa's size in bits for
        float. The decimals of money depend on the engine: 4 on SQL Server, the server's locale on PostgreSQL."""
        return self._str_to_decimal(string_to_convert)

    def _str_to_decimal(self, string_to_convert: str, precision: int | None = None, scale: int | None = None) -> str:
        """Refused rather than rounded by SQL when it has more than `scale` decimals, or more than
        `precision - scale` digits before the decimal separator"""
        not_valid = N_("{value} is not a valid decimal number")
        try:
            # the interface's decimal separator, "." being always accepted
            value = Decimal(string_to_convert.replace(self.display_format.decimal_separator, "."))
        except InvalidOperation:
            raise translatable_err(ValueError, not_valid, value=string_to_convert) from None

        if not value.is_finite():  # NaN, Infinity
            raise translatable_err(ValueError, not_valid, value=string_to_convert)

        if scale is not None:
            exponent = value.normalize().as_tuple().exponent
            assert isinstance(exponent, int)  # a finite number, see above
            decimals = max(0, -exponent)  # 1.50 -> 1: a trailing zero changes nothing
            if decimals > scale:
                msg = N_("{value} has too many decimals ({max} at most)")
                raise translatable_err(ValueError, msg, value=string_to_convert, max=scale)

        if precision is not None:
            max_integer_digits = precision - (scale or 0)
            if max(0, value.adjusted() + 1) > max_integer_digits:
                msg = N_("{value} has too many digits before the decimal separator ({max} at most)")
                raise translatable_err(ValueError, msg, value=string_to_convert, max=max_integer_digits)

        return format(value, "f")  # str() would write 1E+3 or 1E-7, refused by SQL Server

    def _str_to_date(self, string_to_convert: str) -> str:
        for format_to_try in self.display_format.date_input_formats:
            try:
                my_date = datetime.strptime(string_to_convert, format_to_try)
                return my_date.strftime(DATE_CMD_FORMAT)
            except ValueError:
                continue

        example = _EXAMPLE_DATETIME.strftime(self.display_format.date_format)
        msg = N_("{value} is not a valid date (e.g. {example})")
        raise translatable_err(ValueError, msg, value=string_to_convert, example=example)

    def _str_to_datetime(self, string_to_convert: str) -> str:
        for format_to_try in self.display_format.datetime_input_formats:
            try:
                my_date = datetime.strptime(string_to_convert, format_to_try)
                return my_date.strftime(DATETIME_CMD_FORMAT)
            except ValueError:
                continue

        example = _EXAMPLE_DATETIME.strftime(self.display_format.datetime_format)
        msg = N_("{value} is not a valid date (e.g. {example})")
        raise translatable_err(ValueError, msg, value=string_to_convert, example=example)

    def _str_to_nvarchar(self, string_to_convert: str, type_args: list[str] | None = None) -> str:
        max_size = 255 if not type_args or type_args[0] == "max" else int(type_args[0])

        if len(string_to_convert) > max_size:
            msg = N_("{value} has more characters than allowed (max: {max})")
            raise translatable_err(ValueError, msg, value=string_to_convert, max=max_size)

        return string_to_convert

    def _str_tochar(self, string_to_convert: str, params: list[str] | None = None) -> str:
        size = int(params[0]) if params else 0

        if size == 0:
            raise translatable_err(ValueError, N_("No size declared for the CHAR variable"))

        if len(string_to_convert) != size:
            msg = N_("{value} doesn't have the right size ({size})")
            raise translatable_err(ValueError, msg, value=string_to_convert, size=size)

        return string_to_convert

    def _convert_to_null_value(self, type_name: str) -> str | int:
        null_value_dict = {"int": 0, **dict.fromkeys(DECIMAL_TYPES, "0")}
        default_null_value = " "

        return null_value_dict.get(type_name, default_null_value)


class _ToDisplay:
    def __init__(self, display_format: DisplayFormat):
        self.display_format: DisplayFormat = display_format
        self.func_dict: dict = self._func_dict()

    def transform(self, type_name: str, value_to_convert: str | int) -> str:
        if value_to_convert == "":
            return self._convert_to_null_value(type_name)

        if self.func_dict.get(type_name):
            return self.func_dict[type_name](value_to_convert)

        return str(value_to_convert)

    def _func_dict(self) -> dict:
        return {
            "date": self._date_to_str,
            "datetime": self._datetime_to_str,
            **dict.fromkeys(DECIMAL_TYPES, self._decimal_to_str),
        }

    def _date_to_str(self, value_to_convert: str) -> str:
        return datetime.strptime(value_to_convert, DATE_CMD_FORMAT).strftime(self.display_format.date_format)

    def _datetime_to_str(self, value_to_convert: str) -> str:
        return datetime.strptime(value_to_convert, DATETIME_CMD_FORMAT).strftime(self.display_format.datetime_format)

    def _decimal_to_str(self, value_to_convert: str | int) -> str:
        return str(value_to_convert).replace(".", self.display_format.decimal_separator)

    def _convert_to_null_value(self, type_name: str) -> str:
        null_value_dict = {"int": "0", **dict.fromkeys(DECIMAL_TYPES, "0")}
        default_null_value = ""

        return null_value_dict.get(type_name, default_null_value)


class _FromResult:
    def __init__(self, csv_format: CsvFormat):
        self.csv_format: CsvFormat = csv_format
        self.func_dict: dict = self._func_dict()

    def transform(self, value_to_convert) -> str:
        type_name = str(type(value_to_convert))

        if self.func_dict.get(type_name):
            return self.func_dict[type_name](value_to_convert)
        else:
            return str(value_to_convert)

    def _func_dict(self) -> dict:
        return {
            "<class 'str'>": self._from_string,
            "<class 'decimal.Decimal'>": self._from_number,
            "<class 'float'>": self._from_number,
            "<class 'int'>": self._from_number,
            "<class 'bool'>": self._from_bool,
            "<class 'datetime.datetime'>": self._from_datetime,
            "<class 'datetime.date'>": self._from_date,
            "<class 'NoneType'>": self._from_none,
        }

    def _from_string(self, value: str) -> str:
        if value == " ":
            return ""

        return value

    def _from_number(self, value) -> str:
        if str(value).upper().startswith("0E-"):
            return ""

        if isinstance(value, float):
            value = Decimal(repr(value))  # the digits Python shows for it, without those format() would add
        str_value = format(value, "f") if isinstance(value, Decimal) else str(value)  # str() would write 1E-7

        # remove the trailing zeros of the decimals
        if "." in str_value:
            str_value = str_value.rstrip("0").rstrip(".")

        # use the decimal separator from the csv format
        if "." in str_value:
            str_value = str_value.replace(".", self.csv_format.decimal_separator)

        return str_value

    def _from_bool(self, value: bool) -> str:
        return "1" if value else "0"

    def _from_datetime(self, value: datetime) -> str:
        if value == datetime(1753, 1, 1, 0, 0, 0):  # SQL Server's smallest datetime, used as an empty date
            return ""

        date_format = self.csv_format.datetime_format
        if value.hour == 0 and value.minute == 0 and value.second == 0:
            date_format = self.csv_format.date_format

        return value.strftime(date_format)

    def _from_date(self, value: date) -> str:
        if value == date(1753, 1, 1):  # SQL Server's smallest datetime, used as an empty date
            return ""

        return value.strftime(self.csv_format.date_format)

    def _from_none(self, _) -> str:
        return ""
