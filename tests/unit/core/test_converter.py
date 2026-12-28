"""
Tests for Pytre_Core/sql_query/converter.py

ParamConverter: a query parameter between the text its user types and reads and its value in the SQL command
(to_cmd, to_display). ResultConverter: a value of a query's result to the text of the csv file (from_result).
"""

from datetime import date, datetime
from decimal import Decimal

import pytest

from Pytre_Core.formats import CsvFormat, DisplayFormat
from Pytre_Core.sql_query.converter import DECIMAL_TYPES, ParamConverter, ResultConverter

# ================================================================================
# Fixtures
# ================================================================================


@pytest.fixture
def converter():
    """Parameters typed in French"""
    return ParamConverter(DisplayFormat(date_format="%d/%m/%Y", decimal_separator=","))


@pytest.fixture
def converter_en():
    """Parameters typed in English"""
    return ParamConverter(DisplayFormat(date_format="%Y-%m-%d", decimal_separator="."))


@pytest.fixture
def converter_us():
    """Parameters typed with US-style dates"""
    return ParamConverter(DisplayFormat(date_format="%m/%d/%Y", decimal_separator="."))


@pytest.fixture
def result_converter():
    """Result written to a French csv file"""
    return ResultConverter(CsvFormat(delimiter=";", date_format="%d/%m/%Y", decimal_separator=","))


@pytest.fixture
def result_converter_us():
    """Result written to a csv file with US-style dates"""
    return ResultConverter(CsvFormat(delimiter=",", date_format="%m/%d/%Y", decimal_separator="."))


# ================================================================================
# to_cmd() - Bit Type Conversion
# ================================================================================


@pytest.mark.unit
def test_to_cmd_bit_valid_values(converter):
    """Bit type should accept 0 and 1"""
    assert converter.to_cmd("bit", "0") == 0
    assert converter.to_cmd("bit", "1") == 1


@pytest.mark.unit
def test_to_cmd_bit_invalid_value_raises_error(converter):
    """Bit type should reject values other than 0 or 1"""
    with pytest.raises(ValueError, match="can only be 0 or 1"):
        converter.to_cmd("bit", "2")


@pytest.mark.unit
def test_to_cmd_bit_non_numeric_raises_error(converter):
    """Bit type should reject non-numeric values"""
    with pytest.raises(ValueError, match="is not a valid integer"):
        converter.to_cmd("bit", "true")


# ================================================================================
# to_cmd() - Integer Type Conversion
# ================================================================================


@pytest.mark.unit
def test_to_cmd_int_valid_values(converter):
    """Int type should convert valid integers"""
    assert converter.to_cmd("int", "42") == 42
    assert converter.to_cmd("int", "-10") == -10
    assert converter.to_cmd("int", "0") == 0


@pytest.mark.unit
def test_to_cmd_int_invalid_raises_error(converter):
    """Int type should reject non-integer values"""
    with pytest.raises(ValueError, match="is not a valid integer"):
        converter.to_cmd("int", "3.14")


# ================================================================================
# to_cmd() - Date Type Conversion
# ================================================================================


@pytest.mark.unit
def test_to_cmd_date_french_format(converter):
    """French date should convert to yyyy-mm-dd"""
    result = converter.to_cmd("date", "25/12/2025")
    assert result == "2025-12-25"


@pytest.mark.unit
def test_to_cmd_date_compact_format(converter):
    """Compact format ddmmyyyy should work"""
    result = converter.to_cmd("date", "25122025")
    assert result == "2025-12-25"


@pytest.mark.unit
def test_to_cmd_date_short_year(converter):
    """Short year format dd/mm/yy should work"""
    result = converter.to_cmd("date", "25/12/25")
    assert result == "2025-12-25"


@pytest.mark.unit
@pytest.mark.parametrize("typed", ["2025-12-25", "20251225", "25-12-25", "251225"])
def test_to_cmd_date_english_formats(converter_en, typed):
    """The variants of the display format: with or without separators, the year on 2 or 4 digits"""
    assert converter_en.to_cmd("date", typed) == "2025-12-25"


@pytest.mark.regression
@pytest.mark.parametrize(("fixture", "typed"), [("converter", "251225"), ("converter_en", "251225")])
def test_date_typed_without_separators_reads_a_2_digit_year(request, fixture, typed):
    """A 4-digit year would take digits of the day or month: 251225 read as 2/5/1225 in French"""
    assert request.getfixturevalue(fixture).to_cmd("date", typed) == "2025-12-25"


@pytest.mark.unit
@pytest.mark.parametrize(("fixture", "typed"), [("converter_en", "01/02/2026"), ("converter", "2025-12-25")])
def test_to_cmd_date_in_another_order_is_refused(request, fixture, typed):
    """Refused rather than read wrong: day, month and year must be in the order of the display format"""
    with pytest.raises(ValueError, match="is not a valid date"):
        request.getfixturevalue(fixture).to_cmd("date", typed)


@pytest.mark.unit
def test_to_cmd_date_invalid_raises_error(converter):
    """Invalid date should raise ValueError"""
    with pytest.raises(ValueError, match="is not a valid date"):
        converter.to_cmd("date", "32/13/2025")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("fixture", "type_name", "example"),
    [
        ("converter", "date", "31/12/2025"),
        ("converter_en", "date", "2025-12-31"),
        ("converter", "datetime", "31/12/2025 23:59:59"),
        ("converter_en", "datetime", "2025-12-31 23:59:59"),
    ],
)
def test_an_invalid_date_tells_an_example_in_the_display_format(request, fixture, type_name, example):
    """The expected format shown as a date written in it, whatever the order of its day, month and year"""
    with pytest.raises(ValueError, match=f"\\(e.g. {example}\\)$"):
        request.getfixturevalue(fixture).to_cmd(type_name, "invalid")


# ================================================================================
# to_cmd() - DateTime Type Conversion
# ================================================================================


@pytest.mark.unit
def test_to_cmd_datetime_french_format(converter):
    """French datetime should convert properly"""
    result = converter.to_cmd("datetime", "25/12/2025 14:30:00")
    assert result == "2025-12-25 14:30:00"


@pytest.mark.unit
@pytest.mark.parametrize("typed", ["2025-12-25 14:30:00", "251225 14:30:00"])
def test_to_cmd_datetime_english_formats(converter_en, typed):
    assert converter_en.to_cmd("datetime", typed) == "2025-12-25 14:30:00"


@pytest.mark.unit
def test_to_cmd_datetime_invalid_raises_error(converter):
    """Invalid datetime should raise ValueError"""
    with pytest.raises(ValueError, match="is not a valid date"):
        converter.to_cmd("datetime", "invalid")


# ================================================================================
# to_cmd() - Decimal Types Conversion
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(
    ("typed", "expected"), [("1,5", "1.5"), ("1.5", "1.5"), ("-12,50", "-12.50"), (" 2,25 ", "2.25")]
)
def test_to_cmd_decimal_french_accepts_the_comma_and_the_point(converter, typed, expected):
    """Written with a point for SQL, whatever the separator typed"""
    assert converter.to_cmd("decimal", typed) == expected


@pytest.mark.unit
def test_to_cmd_decimal_english_accepts_the_point_only(converter_en):
    assert converter_en.to_cmd("decimal", "1.5") == "1.5"

    with pytest.raises(ValueError, match="is not a valid decimal number"):
        converter_en.to_cmd("decimal", "1,5")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("fixture", "typed"),
    [("converter", "1 000"), ("converter", "1.000,5"), ("converter", "1,234.5"), ("converter_en", "1,000")],
)
def test_to_cmd_decimal_refuses_a_thousands_separator(request, fixture, typed):
    """None is accepted: so the comma and the point can both stand for the decimal separator without ambiguity"""
    with pytest.raises(ValueError, match="is not a valid decimal number"):
        request.getfixturevalue(fixture).to_cmd("decimal", typed)


@pytest.mark.unit
@pytest.mark.parametrize(("typed", "expected"), [("1e3", "1000"), ("1e-7", "0.0000001"), ("1E+2", "100")])
def test_to_cmd_decimal_is_written_without_exponent(converter, typed, expected):
    """SQL Server refuses to convert a text like 1E+3 or 1E-7 to a decimal"""
    assert converter.to_cmd("decimal", typed) == expected


@pytest.mark.unit
@pytest.mark.parametrize("typed", ["abc", "NaN", "Infinity", "-inf", "1,5,5"])
def test_to_cmd_decimal_invalid_raises_error(converter, typed):
    with pytest.raises(ValueError, match="is not a valid decimal number"):
        converter.to_cmd("decimal", typed)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("type_name", "type_args", "typed", "expected"),
    [
        ("decimal", ["18", "2"], "1,55", "1.55"),
        ("decimal", ["18", "1"], "1,50", "1.50"),  # a trailing zero changes nothing
        ("numeric", ["5", "2"], "123", "123"),
        ("decimal", ["18", "2"], "1000", "1000"),  # 1E+3 once normalized: 0 decimals, not -3
    ],
)
def test_to_cmd_decimal_within_its_declared_size(converter, type_name, type_args, typed, expected):
    assert converter.to_cmd(type_name, typed, type_args) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("type_name", "type_args", "typed", "error"),
    [
        ("decimal", ["18", "2"], "1,555", "too many decimals \\(2 at most\\)"),
        ("numeric", ["10"], "1,5", "too many decimals \\(0 at most\\)"),  # scale 0 when only the precision is
        ("decimal", ["5", "2"], "1234", "too many digits before the decimal separator \\(3 at most\\)"),
    ],
)
def test_to_cmd_decimal_beyond_its_declared_size_is_refused(converter, type_name, type_args, typed, error):
    """Refused rather than rounded by SQL: the query would run with a value the user didn't type"""
    with pytest.raises(ValueError, match=error):
        converter.to_cmd(type_name, typed, type_args)


@pytest.mark.unit
@pytest.mark.parametrize("type_name", ["decimal", "numeric"])
def test_to_cmd_decimal_without_declared_size_is_unchecked(converter, type_name):
    """(18, 0) on SQL Server but unlimited on PostgreSQL: nothing is true for both"""
    assert converter.to_cmd(type_name, "0,123456") == "0.123456"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("type_name", "type_args"), [("money", None), ("smallmoney", None), ("float", ["53"]), ("real", None)]
)
def test_to_cmd_unchecked_decimal_types(converter, type_name, type_args):
    """money's decimals depend on the engine, float's size is in bits: no size is checked"""
    assert converter.to_cmd(type_name, "1,234567", type_args) == "1.234567"


@pytest.mark.unit
@pytest.mark.parametrize("type_name", DECIMAL_TYPES)
def test_to_cmd_empty_decimal_returns_zero(converter, type_name):
    """As for int: an empty text isn't a number SQL can convert"""
    assert converter.to_cmd(type_name, "") == "0"


# ================================================================================
# to_cmd() - String Type Conversion (nvarchar, varchar, text)
# ================================================================================


@pytest.mark.unit
def test_to_cmd_nvarchar_valid(converter):
    """Nvarchar should accept strings within max size"""
    result = converter.to_cmd("nvarchar", "Hello", type_args=["50"])
    assert result == "Hello"


@pytest.mark.unit
def test_to_cmd_nvarchar_max(converter):
    """Nvarchar with 'max' should use default max size of 255"""
    # When type_args is ["max"], max_size is 255 (see _str_to_nvarchar)
    long_string = "a" * 255
    result = converter.to_cmd("nvarchar", long_string, type_args=["max"])
    assert result == long_string


@pytest.mark.unit
def test_to_cmd_nvarchar_too_long_raises_error(converter):
    """Nvarchar should reject strings exceeding max size"""
    with pytest.raises(ValueError, match="has more characters than allowed"):
        converter.to_cmd("nvarchar", "Hello World", type_args=["5"])


@pytest.mark.unit
def test_to_cmd_varchar_valid(converter):
    """Varchar should work like nvarchar"""
    result = converter.to_cmd("varchar", "Test", type_args=["10"])
    assert result == "Test"


# ================================================================================
# to_cmd() - Char Type Conversion (fixed length)
# ================================================================================


@pytest.mark.unit
def test_to_cmd_char_exact_length(converter):
    """Char should accept exact length strings"""
    result = converter.to_cmd("char", "ABC", type_args=["3"])
    assert result == "ABC"


@pytest.mark.unit
def test_to_cmd_char_wrong_length_raises_error(converter):
    """Char should reject strings of wrong length"""
    with pytest.raises(ValueError, match="doesn't have the right size"):
        converter.to_cmd("char", "AB", type_args=["3"])


@pytest.mark.unit
def test_to_cmd_char_no_size_raises_error(converter):
    """Char without size should raise error"""
    with pytest.raises(ValueError, match="No size declared"):
        converter.to_cmd("char", "ABC")


# ================================================================================
# to_cmd() - Empty String (Null Values)
# ================================================================================


@pytest.mark.unit
def test_to_cmd_empty_string_int_returns_zero(converter):
    """Empty string for int should return 0"""
    result = converter.to_cmd("int", "")
    assert result == 0


@pytest.mark.unit
def test_to_cmd_empty_string_default_returns_space(converter):
    """Empty string for other types should return space"""
    result = converter.to_cmd("nvarchar", "")
    assert result == " "


# ================================================================================
# to_cmd() - Unknown Types (passthrough)
# ================================================================================


@pytest.mark.unit
def test_to_cmd_unknown_type_passthrough(converter):
    """Unknown types should pass through unchanged"""
    result = converter.to_cmd("unknown_type", "some value")
    assert result == "some value"


# ================================================================================
# to_display() - Date and DateTime Display
# ================================================================================


@pytest.mark.unit
def test_to_display_date_french_format(converter):
    """Date should convert from yyyy-mm-dd to dd/mm/yyyy"""
    result = converter.to_display("date", "2025-12-25")
    assert result == "25/12/2025"


@pytest.mark.unit
def test_to_display_date_english_format(converter_en):
    assert converter_en.to_display("date", "2025-12-25") == "2025-12-25"


@pytest.mark.unit
def test_to_display_date_us_format(converter_us):
    """Date should respect US format mm/dd/yyyy"""
    result = converter_us.to_display("date", "2025-12-25")
    assert result == "12/25/2025"


@pytest.mark.unit
def test_to_display_datetime_french_format(converter):
    """DateTime should convert to dd/mm/yyyy hh:mm:ss"""
    result = converter.to_display("datetime", "2025-12-25 14:30:00")
    assert result == "25/12/2025 14:30:00"


@pytest.mark.unit
def test_to_display_empty_date_returns_empty(converter):
    """Empty date should return empty string"""
    result = converter.to_display("date", "")
    assert result == ""


# ================================================================================
# to_display() - Decimal Display
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize("type_name", DECIMAL_TYPES)
def test_to_display_decimal_uses_the_decimal_separator_of_the_interface(converter, converter_en, type_name):
    """A value written with a point, by the query file or by to_cmd()"""
    assert converter.to_display(type_name, "12.5") == "12,5"
    assert converter_en.to_display(type_name, "12.5") == "12.5"


@pytest.mark.unit
@pytest.mark.parametrize("type_name", DECIMAL_TYPES)
def test_to_display_empty_decimal_returns_zero(converter, type_name):
    assert converter.to_display(type_name, "") == "0"


# ================================================================================
# to_display() - Unknown Types
# ================================================================================


@pytest.mark.unit
def test_to_display_unknown_type_passthrough(converter):
    """Unknown types should pass through unchanged"""
    result = converter.to_display("unknown", "test")
    assert result == "test"


# ================================================================================
# from_result() - String Results
# ================================================================================


@pytest.mark.unit
def test_from_result_string(result_converter):
    """String results should pass through"""
    result = result_converter.from_result("Hello World")
    assert result == "Hello World"


@pytest.mark.unit
def test_from_result_string_single_space_becomes_empty(result_converter):
    """Single space string should become empty"""
    result = result_converter.from_result(" ")
    assert result == ""


# ================================================================================
# from_result() - Numeric Results
# ================================================================================


@pytest.mark.unit
def test_from_result_int(result_converter):
    """Integer should convert to string"""
    result = result_converter.from_result(42)
    assert result == "42"


@pytest.mark.unit
def test_from_result_float(result_converter):
    """Float should convert to string with decimal separator"""
    result = result_converter.from_result(3.14)
    assert result == "3,14"


@pytest.mark.unit
def test_from_result_float_trailing_zeros_removed(result_converter):
    """Trailing zeros should be removed from floats"""
    result = result_converter.from_result(3.10)
    assert result == "3,1"


@pytest.mark.unit
def test_from_result_float_us_decimal(result_converter_us):
    """US converter should use dot as decimal separator"""
    result = result_converter_us.from_result(3.14)
    assert result == "3.14"


@pytest.mark.unit
def test_from_result_decimal(result_converter):
    """Decimal should convert with proper separator"""
    result = result_converter.from_result(Decimal("123.45"))
    assert result == "123,45"


@pytest.mark.unit
def test_from_result_scientific_notation_becomes_empty(result_converter):
    """Scientific notation 0E-XX should become empty"""
    result = result_converter.from_result(Decimal("0E-10"))
    assert result == ""


@pytest.mark.regression
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("1E-7"), "0,0000001"),
        (Decimal("-5E-7"), "-0,0000005"),
        (Decimal("1E+3"), "1000"),
        (1e-07, "0,0000001"),
        (1e16, "10000000000000000"),
        (0.1, "0,1"),  # the digits Python shows, not the float's binary ones
    ],
)
def test_from_result_number_is_never_written_with_an_exponent(result_converter, value, expected):
    """A spreadsheet doesn't read 1E-7 or 1e+16 as the other numbers of the file"""
    assert result_converter.from_result(value) == expected


# ================================================================================
# from_result() - Boolean Results
# ================================================================================


@pytest.mark.unit
def test_from_result_bool_true(result_converter):
    """True is written 1, the same in every language"""
    result = result_converter.from_result(True)
    assert result == "1"


@pytest.mark.unit
def test_from_result_bool_false(result_converter):
    """False is written 0, the same in every language"""
    result = result_converter.from_result(False)
    assert result == "0"


# ================================================================================
# from_result() - DateTime Results
# ================================================================================


@pytest.mark.unit
def test_from_result_datetime_with_time(result_converter):
    """DateTime with time should include time in result"""
    dt = datetime(2025, 12, 25, 14, 30, 0)
    result = result_converter.from_result(dt)
    assert result == "25/12/2025 14:30:00"


@pytest.mark.unit
def test_from_result_datetime_midnight_only_date(result_converter):
    """DateTime at midnight should only show date"""
    dt = datetime(2025, 12, 25, 0, 0, 0)
    result = result_converter.from_result(dt)
    assert result == "25/12/2025"


@pytest.mark.unit
def test_from_result_datetime_sql_min_becomes_empty(result_converter):
    """SQL Server min datetime (1753-01-01) should become empty"""
    dt = datetime(1753, 1, 1, 0, 0, 0)
    result = result_converter.from_result(dt)
    assert result == ""


@pytest.mark.unit
def test_from_result_date(result_converter):
    """A plain date (not datetime) should use the date format of the csv"""
    d = date(2025, 12, 25)
    result = result_converter.from_result(d)
    assert result == "25/12/2025"


@pytest.mark.unit
def test_from_result_date_us_format(result_converter_us):
    """A plain date should respect the configured date format of the csv"""
    d = date(2025, 12, 25)
    result = result_converter_us.from_result(d)
    assert result == "12/25/2025"


@pytest.mark.unit
def test_from_result_date_sql_min_becomes_empty(result_converter):
    """SQL Server min date (1753-01-01) should become empty, same rule as datetime"""
    d = date(1753, 1, 1)
    result = result_converter.from_result(d)
    assert result == ""


@pytest.mark.unit
def test_from_result_date_is_not_confused_with_datetime(result_converter):
    """type() dispatch is exact - a plain date must never hit the datetime handler
    (which would fail: date has no .hour/.minute/.second)"""
    d = date(2025, 12, 25)
    dt = datetime(2025, 12, 25, 14, 30, 0)

    assert result_converter.from_result(d) == "25/12/2025"
    assert result_converter.from_result(dt) == "25/12/2025 14:30:00"


# ================================================================================
# from_result() - None Results
# ================================================================================


@pytest.mark.unit
def test_from_result_none(result_converter):
    """None should convert to empty string"""
    result = result_converter.from_result(None)
    assert result == ""


# ================================================================================
# from_result() - Unknown Types
# ================================================================================


@pytest.mark.unit
def test_from_result_unknown_type(result_converter):
    """Unknown types should convert to string"""

    class CustomClass:
        def __str__(self):
            return "custom"

    result = result_converter.from_result(CustomClass())
    assert result == "custom"


# ================================================================================
# Edge Cases
# ================================================================================


@pytest.mark.unit
def test_param_and_result_converters_use_their_own_format():
    """The interface and the csv file have formats of their own: each converter only reads its own"""
    param_converter = ParamConverter(DisplayFormat(date_format="%Y-%m-%d", decimal_separator="."))
    result_converter = ResultConverter(CsvFormat(delimiter=";", date_format="%d/%m/%Y", decimal_separator=","))

    assert param_converter.to_display("date", "2025-12-25") == "2025-12-25"
    assert result_converter.from_result(date(2025, 12, 25)) == "25/12/2025"
    assert result_converter.from_result(3.14) == "3,14"


@pytest.mark.unit
def test_to_cmd_date_tries_multiple_formats(converter):
    """Date conversion should try multiple formats"""
    # Should accept both dd/mm/yyyy and ddmmyyyy
    assert converter.to_cmd("date", "25/12/2025") == "2025-12-25"
    assert converter.to_cmd("date", "25122025") == "2025-12-25"
    assert converter.to_cmd("date", "25/12/25") == "2025-12-25"
