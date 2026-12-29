"""
Tests for Pytre/sql_query/query_execute.py
"""

from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import pymssql
import pytest

import Pytre_Core.i18n as i18n
from Pytre_Core.context import AppContext, AppMode
from Pytre_Core.formats import CsvFormat, DisplayFormat
from Pytre_Core.i18n import N_, translatable_err
from Pytre_Core.remote_http import (
    RemoteExecutionError,
    RemoteHTTPStatusError,
    RemoteRequestError,
    RemoteStopped,
)
from Pytre_Core.remote_job import RemoteCursor
from Pytre_Core.sql_query.converter import ResultConverter
from Pytre_Core.sql_query.execute_config import LocalExecuteCfg, RemoteExecuteCfg
from Pytre_Core.sql_query.query_drivers_client import ServerConnectionError
from Pytre_Core.sql_query.query_execute import QueryExecute

# ================================================================================
# Fixtures
# ================================================================================


@pytest.fixture
def mock_settings():
    """Mock Settings for QueryExecute"""
    return Mock()


@pytest.fixture
def mock_cursor():
    cursor = MagicMock()
    cursor.__enter__ = Mock(return_value=cursor)
    cursor.__exit__ = Mock(return_value=False)
    cursor.description = [("col1",), ("col2",)]
    cursor.__iter__ = Mock(return_value=iter([]))
    return cursor


@pytest.fixture
def mock_conn(mock_cursor):
    conn = MagicMock()
    conn.__enter__ = Mock(return_value=conn)
    conn.__exit__ = Mock(return_value=False)
    conn.cursor = Mock(return_value=mock_cursor)
    return conn


@pytest.fixture
def mock_server():
    server = Mock()
    server.id = "SRV1"
    server.charset = "UTF-8"
    return server


@pytest.fixture(autouse=True)
def patched_get_connection(mock_conn, monkeypatch):
    """_execute_local() gets its connection via the free function get_connection(server)
    (Pytre_Core/sql_query/query_drivers_client.py, imported into query_execute's own namespace) rather
    than a server.get_connection() method - patch it at that namespace (not query_drivers_client itself,
    since that's where _execute_local() actually looks the name up) so every test exercising the
    local execution path gets mock_conn without touching a real SQL driver."""
    monkeypatch.setattr("Pytre_Core.sql_query.query_execute.get_connection", Mock(return_value=mock_conn))


@pytest.fixture
def exec_app_ctx(mock_settings, mock_server):
    ctx = Mock()
    ctx.settings = mock_settings
    ctx.servers = Mock()
    ctx.servers.servers_dict = {"SRV1": mock_server}
    return ctx


@pytest.fixture
def exec_user_ctx():
    ctx = Mock()
    ctx.user_logs = Mock()
    ctx.user_logs.db_path = "/fake/path/Pytre_Logs.db"  # must stay picklable (goes through a real mp.Queue)
    ctx.user = Mock()
    ctx.user.username = "u1"
    ctx.user.display_name = "User One"
    ctx.display_format = DisplayFormat()
    return ctx


@pytest.fixture
def base_config(tmp_path):
    return LocalExecuteCfg(
        query_id="Q1",
        server_id="SRV1",
        cmd_template="SELECT %(p)s",
        cmd_parameters={"p": 1},
        extract_file=Path(),
        params_metadata={},
    )


class _FakeRemote:
    """Minimal stand-in for RemoteServer - QueryExecute only calls .id and .execute()."""

    def __init__(self, columns: tuple[str, ...], rows: list[tuple], error: Exception | None = None):
        self.id = "REMOTE1"
        self._columns = columns
        self._rows = rows
        self._error = error
        self.should_stop = None

    @contextmanager
    def execute(self, query_id, template_hash, display_format, display_parameters, should_stop=lambda: False):
        self.should_stop = should_stop
        if self._error is not None:
            raise self._error
        # a real RemoteCursor, not a hand-rolled stand-in - production code does a genuine
        # isinstance(cursor, RemoteCursor) check now, duck-typing alone would fail it
        yield RemoteCursor(self._columns, (row for row in self._rows))


@pytest.fixture
def fake_remote() -> _FakeRemote:
    return _FakeRemote(columns=("col1", "col2"), rows=[("a", "1"), ("b", "2")])


@pytest.fixture
def remote_config(fake_remote) -> RemoteExecuteCfg:
    return RemoteExecuteCfg(
        query_id="Q1",  # display label (extract filename / UserLogs) - distinct from remote_query_id on purpose
        remote_query_id="RQ1",  # collision-proof id actually sent over the wire
        server_id="REMOTE_SQL_SRV",
        remote_server=fake_remote,
        template_hash="hash1",
        display_format=DisplayFormat(date_format="%Y-%m-%d", decimal_separator="."),
        display_parameters={"p": "v"},
        extract_file=Path(),
        params_metadata={},
    )


@pytest.fixture
def mock_query(base_config):
    """Minimal stand-in for Query - QueryExecute only calls update_values()/values_ok()/
    get_exec_config(). Override get_exec_config's return value to exercise a different
    LocalExecuteCfg/RemoteExecuteCfg."""
    query = Mock()
    query.update_values = Mock(return_value=True)
    query.values_ok = Mock(return_value=True)
    query.get_exec_config = Mock(return_value=base_config)
    query.display_format = DisplayFormat()
    return query


@pytest.fixture
def qe(exec_app_ctx, exec_user_ctx, mock_query):
    """A QueryExecute wired to mock_query by default."""
    return QueryExecute(exec_app_ctx, exec_user_ctx, query=mock_query)


# ================================================================================
# QueryExecute._get_server
# ================================================================================


@pytest.mark.unit
def test_query_execute_get_server_found(exec_app_ctx, exec_user_ctx, mock_server):
    qe = QueryExecute(exec_app_ctx, exec_user_ctx)

    result = qe._get_server("SRV1")

    assert result is mock_server


@pytest.mark.unit
def test_query_execute_get_server_not_found(exec_app_ctx, exec_user_ctx):
    qe = QueryExecute(exec_app_ctx, exec_user_ctx)

    result = qe._get_server("UNKNOWN")

    assert result is None


# ================================================================================
# QueryExecute._load_exec_config
# ================================================================================


@pytest.mark.unit
def test_load_exec_config_requires_a_query(exec_app_ctx, exec_user_ctx):
    qe = QueryExecute(exec_app_ctx, exec_user_ctx)

    with pytest.raises(ValueError, match="query is required"):
        qe._load_exec_config("SRV1", True)


@pytest.mark.unit
def test_load_exec_config_local_sets_server_and_config(qe, base_config):
    qe._load_exec_config("SRV1", True)

    assert qe.config is base_config
    assert qe.server is not None
    assert qe.remote is None
    assert qe.converter is not None and qe.converter.csv_format is base_config.csv_format


@pytest.mark.unit
def test_load_exec_config_asks_the_query_for_the_csv_format_given(qe, mock_query):
    """The execution process gives the user's csv format with the task: the config, then the converter, use it"""
    csv_format = CsvFormat(delimiter="|")

    qe._load_exec_config("SRV1", True, csv_format)

    mock_query.get_exec_config.assert_called_once_with(server_id="SRV1", file_output=True, csv_format=csv_format)


@pytest.mark.unit
@pytest.mark.parametrize("csv_format", [None, CsvFormat(delimiter="|")])
def test_execute_passes_the_csv_format_on(qe, csv_format):
    with patch.object(qe, "_load_exec_config", side_effect=ValueError("stop here")) as load:
        qe.execute(server_id="SRV1", csv_format=csv_format)

    load.assert_called_once_with("SRV1", True, csv_format)


@pytest.mark.unit
def test_load_exec_config_local_unknown_server_leaves_server_none(qe, mock_query, base_config):
    mock_query.get_exec_config.return_value = replace(base_config, server_id="UNKNOWN")

    qe._load_exec_config("UNKNOWN", True)

    assert qe.server is None
    assert qe.config is not None


@pytest.mark.unit
def test_load_exec_config_remote_sets_remote_and_skips_local_lookup(qe, mock_query, remote_config, fake_remote):
    mock_query.get_exec_config.return_value = remote_config

    qe._load_exec_config("", True)

    assert qe.remote is fake_remote
    assert qe.server is None
    assert qe.config is remote_config
    assert qe.converter is not None and qe.converter.csv_format is remote_config.csv_format


# ================================================================================
# QueryExecute._check_exec_config
# ================================================================================


@pytest.mark.unit
def test_check_exec_config_raises_if_config_missing(exec_app_ctx, exec_user_ctx):
    qe = QueryExecute(exec_app_ctx, exec_user_ctx)

    with pytest.raises(ValueError, match="config missing"):
        qe._check_exec_config()


@pytest.mark.unit
def test_check_exec_config_raises_if_extract_file_exists(qe, base_config, tmp_path):
    existing = tmp_path / "existing.csv"
    existing.write_text("data")
    qe.config = replace(base_config, extract_file=existing)

    with pytest.raises(FileExistsError):
        qe._check_exec_config()


@pytest.mark.unit
def test_check_exec_config_raises_if_local_server_not_set(qe, base_config):
    qe.config = base_config
    qe.server = None

    with pytest.raises(ValueError, match="no server set"):
        qe._check_exec_config()


@pytest.mark.unit
def test_check_exec_config_raises_if_local_cmd_template_empty(qe, mock_server, base_config):
    qe.config = replace(base_config, cmd_template="")
    qe.server = mock_server

    with pytest.raises(ValueError, match="cmd_template"):
        qe._check_exec_config()


@pytest.mark.unit
def test_check_exec_config_raises_if_remote_not_set(qe, remote_config):
    qe.config = remote_config
    qe.remote = None

    with pytest.raises(ValueError, match="remote"):
        qe._check_exec_config()


@pytest.mark.unit
def test_check_exec_config_raises_if_template_hash_empty(qe, remote_config, fake_remote):
    qe.config = replace(remote_config, template_hash="")
    qe.remote = fake_remote

    with pytest.raises(ValueError, match="template_hash"):
        qe._check_exec_config()


@pytest.mark.unit
def test_check_exec_config_passes_for_a_valid_local_config(qe, mock_server, base_config):
    qe.config = base_config
    qe.server = mock_server

    qe._check_exec_config()  # must not raise


# ================================================================================
# QueryExecute.execute - local
# ================================================================================


@pytest.mark.unit
def test_execute_requires_a_query(exec_app_ctx, exec_user_ctx):
    qe = QueryExecute(exec_app_ctx, exec_user_ctx)

    with pytest.raises(ValueError, match="query is required"):
        qe.execute()


@pytest.mark.unit
def test_execute_returns_error_if_values_invalid(qe, mock_query):
    mock_query.values_ok.return_value = False

    result = qe.execute()

    assert result == (-1, None)


@pytest.mark.unit
def test_execute_returns_error_if_load_or_check_fails(qe, mock_query, base_config):
    """Covers both _load_exec_config and _check_exec_config failures - execute()'s try/except
    around them doesn't distinguish, any exception there is reported the same way."""
    mock_query.get_exec_config.return_value = replace(base_config, server_id="UNKNOWN")

    result = qe.execute()

    assert result == (-1, None)


@pytest.mark.unit
def test_execute_returns_error_if_stop_requested(qe):
    qe.stop_requested.set()

    result = qe.execute()

    assert result == (-1, None)


@pytest.mark.unit
def test_execute_handles_operational_error(qe, mock_cursor):
    mock_cursor.execute = Mock(side_effect=ServerConnectionError("connection failed"))

    result = qe.execute()

    assert result == (-1, None)


@pytest.mark.unit
def test_execute_handles_programming_error(qe, mock_cursor):
    mock_cursor.execute = Mock(side_effect=pymssql._pymssql.ProgrammingError("bad sql"))

    result = qe.execute()

    assert result == (-1, None)


@pytest.mark.unit
def test_execute_handles_unexpected_driver_error(qe, mock_cursor):
    mock_cursor.execute = Mock(side_effect=pymssql._pymssql.OperationalError("boom"))

    result = qe.execute()

    assert result == (-1, None)


@pytest.mark.unit
def test_execute_handles_any_other_unexpected_error(qe, mock_cursor):
    """execute() now owns the whole orchestration (was split between Query.execute()'s
    catch-all and QueryExecute.execute() previously) - a plain, non-driver exception raised
    while running the query is caught here too, not just driver-specific ones."""
    mock_cursor.execute = Mock(side_effect=ValueError("boom"))

    result = qe.execute()

    assert result == (-1, None)


@pytest.mark.unit
def test_execute_returns_list_when_no_extract_file(qe, mock_cursor):
    mock_cursor.__iter__ = Mock(return_value=iter([("a", 1), ("b", 2)]))

    rows_count, output = qe.execute()

    assert rows_count == 2
    assert isinstance(output, list)
    assert output[0] == ["col1", "col2"]
    assert len(output) == 3  # header + 2 rows


@pytest.mark.unit
def test_execute_writes_to_file_and_logs(qe, mock_query, base_config, mock_cursor, tmp_path):
    mock_cursor.__iter__ = Mock(return_value=iter([("a", 1)]))
    extract_file = tmp_path / "out.csv"
    mock_query.get_exec_config.return_value = replace(base_config, extract_file=extract_file)

    rows_count, output_path = qe.execute()

    assert rows_count == 1
    assert output_path == extract_file
    assert extract_file.exists()
    assert qe.user_ctx.user_logs.insert_exec.called


@pytest.mark.unit
def test_execute_removes_file_on_permission_error(qe, mock_query, base_config, tmp_path):
    extract_file = tmp_path / "out.csv"
    mock_query.get_exec_config.return_value = replace(base_config, extract_file=extract_file)

    with patch.object(qe, "_extract_to_file", side_effect=PermissionError()):
        result = qe.execute()

    assert result == (-1, None)
    assert not extract_file.exists()


@pytest.mark.unit
def test_execute_handles_file_not_found_error(qe, mock_query, base_config, tmp_path):
    extract_file = tmp_path / "sub" / "out.csv"
    mock_query.get_exec_config.return_value = replace(base_config, extract_file=extract_file)

    with patch.object(qe, "_extract_to_file", side_effect=FileNotFoundError("[Errno 2] No such file or directory")):
        result = qe.execute()

    assert result == (-1, None)


@pytest.mark.unit
def test_execute_end_writes_user_log_and_central_log_if_enabled(qe, exec_app_ctx, exec_user_ctx):
    import queue as queue_module

    qe._load_exec_config("SRV1", True)
    qe.queue = queue_module.Queue()  # avoid multiprocessing.Queue's async pickling for this in-process check
    exec_app_ctx.settings.logs_are_on = True

    start = datetime(2026, 1, 1, 10, 0, 0)
    end = datetime(2026, 1, 1, 10, 0, 5)
    qe._execute_log_results(start, end, 5)

    exec_user_ctx.user_logs.insert_exec.assert_called_once()
    # central_log message queued since logs_are_on is True
    messages = []
    while not qe.queue.empty():
        messages.append(qe.queue.get())
    central_log_infos = next(m[1] for m in messages if m[0] == "central_log")
    assert central_log_infos["user_id"] == "u1"
    assert central_log_infos["user_display_name"] == "User One"


@pytest.mark.unit
def test_execute_end_shows_the_rows_extracted_with_the_thousands_separator_of_the_user(qe, exec_user_ctx):
    import queue as queue_module

    qe._load_exec_config("SRV1", True)
    qe.queue = queue_module.Queue()
    exec_user_ctx.display_format = DisplayFormat(thousands_separator="\u00a0", decimal_separator=",")

    qe._execute_log_results(datetime(2026, 1, 1), datetime(2026, 1, 1, 0, 0, 1), 12345)

    texts = []
    while not qe.queue.empty():
        texts.append(str(qe.queue.get()[1]))
    assert any("Extracted rows: 12\u00a0345" in text for text in texts)


@pytest.mark.unit
def test_execute_end_skips_central_log_if_disabled(qe, exec_app_ctx, exec_user_ctx):
    import queue as queue_module

    qe._load_exec_config("SRV1", True)
    qe.queue = queue_module.Queue()
    exec_app_ctx.settings.logs_are_on = False

    qe._execute_log_results(datetime(2026, 1, 1), datetime(2026, 1, 1, 0, 0, 1), 1)

    messages = []
    while not qe.queue.empty():
        messages.append(qe.queue.get())
    assert not any(m[0] == "central_log" for m in messages)


# ================================================================================
# QueryExecute._extract_to_list / _extract_to_file / _convert_sql_record
# ================================================================================


@pytest.mark.unit
def test_extract_to_list_stops_if_requested(exec_app_ctx, exec_user_ctx, mock_cursor):
    qe = QueryExecute(exec_app_ctx, exec_user_ctx)
    mock_cursor.__iter__ = Mock(return_value=iter([("a", 1), ("b", 2)]))
    qe.server = exec_app_ctx.servers.servers_dict["SRV1"]
    qe.converter = ResultConverter(CsvFormat())
    qe.stop_requested.set()

    rows_count, buffer = qe._extract_to_list(mock_cursor)

    assert rows_count == 0
    assert buffer == []


@pytest.mark.unit
@pytest.mark.parametrize(
    "records, description, expected_rows",
    [
        pytest.param([], [("col1",), ("col2",)], 0, id="empty_with_header"),
        pytest.param([], None, 0, id="empty_without_header"),
        pytest.param([("a", 1), ("b", 2), ("c", 3)], [("col1",), ("col2",)], 3, id="rows_with_header"),
        pytest.param([("a", 1), ("b", 2), ("c", 3)], None, 3, id="rows_without_header"),
    ],
)
def test_extract_to_list_counts_the_rows_but_not_the_header(
    exec_app_ctx, exec_user_ctx, mock_cursor, records, description, expected_rows
):
    qe = QueryExecute(exec_app_ctx, exec_user_ctx)
    mock_cursor.__iter__ = Mock(return_value=iter(records))
    mock_cursor.description = description
    qe.server = exec_app_ctx.servers.servers_dict["SRV1"]
    qe.converter = ResultConverter(CsvFormat())

    rows_count, buffer = qe._extract_to_list(mock_cursor)

    assert rows_count == expected_rows
    assert len(buffer) == expected_rows + (1 if description else 0)
    if description:
        assert buffer[0] == ["col1", "col2"]


@pytest.mark.unit
def test_extract_to_file_raises_without_extract_file(exec_app_ctx, exec_user_ctx, mock_cursor):
    qe = QueryExecute(exec_app_ctx, exec_user_ctx)
    qe.config = LocalExecuteCfg()  # extract_file defaults to Path()

    with pytest.raises(ValueError, match="not possible"):
        qe._extract_to_file(mock_cursor)


@pytest.mark.unit
def test_extract_to_file_uses_csv_format_from_config(exec_app_ctx, exec_user_ctx, base_config, mock_cursor, tmp_path):
    qe = QueryExecute(exec_app_ctx, exec_user_ctx)
    qe.server = exec_app_ctx.servers.servers_dict["SRV1"]
    extract_file = tmp_path / "out.csv"
    csv_format = CsvFormat(delimiter="|", quotechar="'", encoding="latin-1")
    qe.config = replace(base_config, extract_file=extract_file, csv_format=csv_format)
    qe.converter = ResultConverter(csv_format)
    mock_cursor.__iter__ = Mock(return_value=iter([("é|x", 1)]))

    rows_count, _path = qe._extract_to_file(mock_cursor)

    assert rows_count == 1
    assert extract_file.read_bytes().decode("latin-1") == "col1|col2\r\n'é|x'|1\r\n"


@pytest.mark.unit
def test_extract_to_file_uses_default_csv_format(exec_app_ctx, exec_user_ctx, base_config, mock_cursor, tmp_path):
    """The defaults of CsvFormat, those of English: comma delimiter, utf-8 with BOM"""
    qe = QueryExecute(exec_app_ctx, exec_user_ctx)
    qe.server = exec_app_ctx.servers.servers_dict["SRV1"]
    extract_file = tmp_path / "out.csv"
    qe.config = replace(base_config, extract_file=extract_file)
    qe.converter = ResultConverter(qe.config.csv_format)
    mock_cursor.__iter__ = Mock(return_value=iter([("a,b", "é")]))

    rows_count, _path = qe._extract_to_file(mock_cursor)

    assert rows_count == 1
    assert extract_file.read_bytes().decode("utf-8-sig") == 'col1,col2\r\n"a,b",é\r\n'


@pytest.mark.unit
def test_extract_to_file_removes_empty_file(exec_app_ctx, exec_user_ctx, base_config, mock_cursor, tmp_path):
    qe = QueryExecute(exec_app_ctx, exec_user_ctx)
    qe.server = exec_app_ctx.servers.servers_dict["SRV1"]
    extract_file = tmp_path / "out.csv"
    qe.config = replace(base_config, extract_file=extract_file)
    qe.converter = ResultConverter(qe.config.csv_format)
    mock_cursor.__iter__ = Mock(return_value=iter([]))

    rows_count, _path = qe._extract_to_file(mock_cursor)

    assert rows_count == 0
    assert not extract_file.exists()


@pytest.mark.unit
def test_extract_to_file_stops_if_requested(exec_app_ctx, exec_user_ctx, base_config, mock_cursor, tmp_path):
    qe = QueryExecute(exec_app_ctx, exec_user_ctx)
    qe.server = exec_app_ctx.servers.servers_dict["SRV1"]
    extract_file = tmp_path / "out.csv"
    qe.config = replace(base_config, extract_file=extract_file)
    qe.converter = ResultConverter(qe.config.csv_format)
    mock_cursor.__iter__ = Mock(return_value=iter([("a", 1), ("b", 2)]))
    qe.stop_requested.set()

    rows_count, path = qe._extract_to_file(mock_cursor)

    assert rows_count == 0
    assert path is None


@pytest.mark.unit
def test_sql_record_to_text_converts_values(exec_app_ctx, exec_user_ctx):
    qe = QueryExecute(exec_app_ctx, exec_user_ctx)
    qe.server = exec_app_ctx.servers.servers_dict["SRV1"]
    qe.converter = ResultConverter(CsvFormat())

    result = qe._convert_sql_record((1, "hello", None))

    # from_result() renders everything as display strings
    assert result == ["1", "hello", ""]


@pytest.mark.unit
def test_sql_record_to_text_without_server_skips_charset_fixup(exec_app_ctx, exec_user_ctx):
    """Mirrors the remote execution path: self.server is None (only self.remote is set in
    practice), so the pymssql/psycopg2 charset fixup must be skipped rather than raising -
    the server already fixed the text up, so there is nothing to do for a remote record."""
    qe = QueryExecute(exec_app_ctx, exec_user_ctx)
    qe.converter = ResultConverter(CsvFormat())

    result = qe._convert_sql_record((1, "hello", None))

    assert result == ["1", "hello", ""]


@pytest.mark.unit
def test_sql_record_to_text_handles_decode_error(exec_app_ctx, exec_user_ctx):
    qe = QueryExecute(exec_app_ctx, exec_user_ctx)
    server = Mock()
    server.charset = "ascii"  # too narrow, forces encode/decode fallback
    qe.server = server
    qe.converter = ResultConverter(CsvFormat())

    result = qe._convert_sql_record(("café",))

    assert result == ["café"]


@pytest.mark.unit
def test_result_is_written_in_the_csv_format_of_the_loaded_config(qe, mock_query, base_config, mock_cursor):
    """The csv format of the execution, not the display format the parameters were typed in"""
    mock_query.display_format = DisplayFormat(date_format="%Y-%m-%d", decimal_separator=".")
    csv_format = CsvFormat(delimiter=";", date_format="%d/%m/%Y", decimal_separator=",")
    mock_query.get_exec_config.return_value = replace(base_config, extract_file=Path(), csv_format=csv_format)
    mock_cursor.__iter__ = Mock(return_value=iter([(Decimal("1.5"), date(2025, 12, 25), True)]))

    qe._load_exec_config("SRV1", False)  # no file: rows as a list
    rows_count, buffer = qe._extract_records(mock_cursor, datetime.now())

    assert rows_count == 1
    assert isinstance(buffer, list)
    assert buffer[1] == ["1,5", "25/12/2025", "1"]


@pytest.mark.unit
def test_message_dates_use_the_display_format(exec_app_ctx, exec_user_ctx):
    exec_user_ctx.display_format = DisplayFormat(date_format="%d/%m/%Y", decimal_separator=",")

    qe = QueryExecute(exec_app_ctx, exec_user_ctx)

    assert qe.print_date_format == "%d/%m/%Y %H:%M:%S"
    assert datetime.strptime(qe._time_log(), "%d/%m/%Y %H:%M:%S")


# ================================================================================
# QueryExecute.execute - remote
# ================================================================================


@pytest.mark.unit
def test_execute_remote_returns_list_when_no_extract_file(qe, mock_query, remote_config):
    mock_query.get_exec_config.return_value = remote_config

    rows_count, output = qe.execute()

    assert rows_count == 2
    assert output == [["col1", "col2"], ["a", "1"], ["b", "2"]]


@pytest.mark.unit
def test_execute_remote_sends_remote_query_id_not_query_id(qe, mock_query, remote_config):
    """Regression: the wire call must use RemoteExecuteCfg.remote_query_id (collision-proof
    Query.file_id) - not query_id (Query.name, the display label used for the extract filename
    and UserLogs, kept separate on purpose)."""
    captured = {}

    @contextmanager
    def spy_execute(query_id, template_hash, display_format, display_parameters, should_stop=lambda: False):
        captured["query_id"] = query_id
        yield RemoteCursor(("col1", "col2"), (row for row in [("a", "1")]))

    remote_config.remote_server.execute = spy_execute
    mock_query.get_exec_config.return_value = remote_config

    qe.execute()

    assert captured["query_id"] == "RQ1"


@pytest.mark.unit
def test_execute_remote_sends_display_format_with_display_parameters(qe, mock_query, remote_config):
    """display_parameters are sent along with the display format they were rendered with,
    so the remote parses them with the client's format and not its own."""
    captured = {}

    @contextmanager
    def spy_execute(query_id, template_hash, display_format, display_parameters, should_stop=lambda: False):
        captured["display_format"] = display_format
        captured["display_parameters"] = display_parameters
        yield RemoteCursor(("col1",), (row for row in [("a",)]))

    remote_config.remote_server.execute = spy_execute
    mock_query.get_exec_config.return_value = remote_config

    qe.execute()

    assert captured["display_format"] == DisplayFormat(date_format="%Y-%m-%d", decimal_separator=".")
    assert captured["display_parameters"] == {"p": "v"}


@pytest.mark.unit
def test_execute_remote_writes_to_file_and_logs(qe, mock_query, remote_config, tmp_path):
    extract_file = tmp_path / "out.csv"
    mock_query.get_exec_config.return_value = replace(remote_config, extract_file=extract_file)

    rows_count, output_path = qe.execute()

    assert rows_count == 2
    assert output_path == extract_file
    assert extract_file.exists()
    assert qe.user_ctx.user_logs.insert_exec.called
    # logged against the remote's id, not a local server
    logged_id = qe.user_ctx.user_logs.insert_exec.call_args[0][0]
    assert logged_id == "REMOTE1"


@pytest.mark.unit
def test_execute_remote_in_client_mode_never_touches_the_settings_database(
    exec_user_ctx, mock_query, remote_config, tmp_path
):
    """CLIENT mode has no KeePass database: a real AppContext raises on any access to settings/servers,
    so the remote execution must complete without needing them (central logs only concern local executions)"""
    extract_file = tmp_path / "out.csv"
    mock_query.get_exec_config.return_value = replace(remote_config, extract_file=extract_file)
    qe = QueryExecute(AppContext(mode=AppMode.CLIENT), exec_user_ctx, query=mock_query)

    rows_count, output_path = qe.execute()

    assert rows_count == 2
    assert output_path == extract_file


@pytest.mark.unit
def test_execute_remote_handles_connection_error(qe, mock_query, remote_config):
    """RemoteServer.execute() never raises a raw httpx2 exception - RemoteRequestError is what
    an unreachable-remote failure actually looks like (see Remote.check_health())."""
    mock_query.get_exec_config.return_value = replace(
        remote_config, remote_server=_FakeRemote(columns=(), rows=[], error=RemoteRequestError("boom"))
    )

    result = qe.execute()

    assert result == (-1, None)


@pytest.mark.unit
def test_execute_remote_handles_server_error(qe, mock_query, remote_config):
    """A RemoteHTTPStatusError (the remote server responded with an error status) is caught by
    the broader `except RemoteError` branch in _execute_remote(), distinct from
    RemoteRequestError (remote unreachable) which has its own branch."""
    mock_query.get_exec_config.return_value = replace(
        remote_config, remote_server=_FakeRemote(columns=(), rows=[], error=RemoteHTTPStatusError("boom"))
    )

    result = qe.execute()

    assert result == (-1, None)


@pytest.mark.unit
def test_execute_remote_handles_empty_result(qe, mock_query, remote_config):
    """A remote result without any column (e.g. a statement returning no result set) gives an
    empty header row too."""
    mock_query.get_exec_config.return_value = replace(remote_config, remote_server=_FakeRemote(columns=(), rows=[]))

    rows_count, output = qe.execute()

    assert rows_count == 0
    assert output == []


@pytest.mark.unit
def test_execute_remote_row_conversion_error_bubbles_up(qe, mock_query, remote_config):
    """A RemoteExecutionError (server-reported __error__ line) propagates all the way out of
    execute() uncaught - it isn't a driver error and isn't ServerConnectionError, so neither
    of execute()'s specific except clauses matches it... but the final `except Exception` does,
    so this documents that it is in fact swallowed and reported as (-1, None), not re-raised."""

    def failing_rows():
        raise RemoteExecutionError("ValueError: boom")
        yield  # pragma: no cover

    class _FailingRemote:
        id = "REMOTE1"

        @contextmanager
        def execute(self, *a, **k):
            yield RemoteCursor(("col1",), failing_rows())

    mock_query.get_exec_config.return_value = replace(remote_config, remote_server=_FailingRemote())

    result = qe.execute()

    assert result == (-1, None)


# ================================================================================
# QueryExecute.execute - remote, stopped or failing while reading
# ================================================================================


class _RowsRemote:
    """Stand-in for RemoteServer whose cursor gives `rows`, then raises `error` if any"""

    id = "REMOTE1"

    def __init__(self, rows: list[tuple], error: Exception | None = None, on_row=None):
        self._rows = rows
        self._error = error
        self._on_row = on_row or (lambda: None)

    def _iter_rows(self):
        for row in self._rows:
            self._on_row()
            yield row
        if self._error is not None:
            raise self._error

    @contextmanager
    def execute(self, *args, **kwargs):
        yield RemoteCursor(("col1",), self._iter_rows())


def _messages(qe: QueryExecute) -> list[str]:
    messages = []
    while not qe.queue.empty():
        messages.append(qe.queue.get()[1])
    return [m for m in messages if isinstance(m, str)]


@pytest.fixture
def qe_with_queue(qe):
    import queue as queue_module

    qe.queue = queue_module.Queue()  # avoid multiprocessing.Queue's async pickling for this in-process check
    return qe


@pytest.mark.unit
def test_execute_remote_lets_the_remote_look_for_a_stop(qe, mock_query, remote_config, fake_remote):
    mock_query.get_exec_config.return_value = remote_config

    qe.execute()

    assert fake_remote.should_stop() is False
    qe.stop_requested.set()
    assert fake_remote.should_stop() is True


@pytest.mark.unit
def test_execute_remote_never_needs_to_kill_the_execution(qe, mock_query, remote_config):
    """The remote stops cooperatively: cannot_stop is never set, the execution process is never terminated"""
    mock_query.get_exec_config.return_value = remote_config
    cannot_stop = Mock()
    qe.cannot_stop = cannot_stop

    qe.execute()

    cannot_stop.set.assert_not_called()


@pytest.mark.unit
def test_execute_remote_stopped_while_executing_is_reported(qe_with_queue, mock_query, remote_config):
    mock_query.get_exec_config.return_value = replace(
        remote_config, remote_server=_FakeRemote(columns=(), rows=[], error=RemoteStopped("stopped"))
    )

    assert qe_with_queue.execute() == (-1, None)
    assert any(m.endswith(" - Execution stopped") for m in _messages(qe_with_queue))


@pytest.mark.unit
def test_execute_remote_error_is_shown_translated(qe_with_queue, mock_query, remote_config, monkeypatch):
    """Its text stays in English for the logs: the console shows the one translated_msg() gives"""
    msgid = N_("Execution lost by {remote}: the server restarted, or the job was abandoned")
    error = translatable_err(RemoteExecutionError, msgid, remote="REMOTE1")
    mock_query.get_exec_config.return_value = replace(
        remote_config, remote_server=_FakeRemote(columns=(), rows=[], error=error)
    )
    monkeypatch.setattr(i18n, "_", lambda text: f"<{text}>")

    assert qe_with_queue.execute() == (-1, None)
    expected = " - Remote server error: <Execution lost by REMOTE1: the server restarted, or the job was abandoned>"
    assert any(m.endswith(expected) for m in _messages(qe_with_queue))


@pytest.mark.unit
@pytest.mark.parametrize(
    "error, message",
    [
        (RemoteStopped("stopped"), "Extraction stopped"),
        (RemoteExecutionError("Execution lost by the remote"), "Remote error: Execution lost by the remote"),
        (RemoteRequestError("Connection lost"), "Remote error: Connection lost"),
    ],
    ids=["stopped", "lost", "network"],
)
def test_execute_remote_failing_while_reading_removes_the_partial_file(
    qe_with_queue, mock_query, remote_config, tmp_path, error, message
):
    extract_file = tmp_path / "out.csv"
    mock_query.get_exec_config.return_value = replace(
        remote_config, extract_file=extract_file, remote_server=_RowsRemote([("a",), ("b",)], error=error)
    )

    assert qe_with_queue.execute() == (-1, None)
    assert not extract_file.exists()
    assert any(m.endswith(message) for m in _messages(qe_with_queue))
    qe_with_queue.user_ctx.user_logs.insert_exec.assert_not_called()


@pytest.mark.unit
def test_execute_stopped_between_two_rows_removes_the_partial_file_and_logs_nothing(
    qe_with_queue, mock_query, remote_config, tmp_path
):
    """A stop seen by the extraction loop itself, between two rows, is an interruption: not a result of 0 rows"""
    extract_file = tmp_path / "out.csv"
    remote = _RowsRemote([("a",), ("b",), ("c",)], on_row=qe_with_queue.stop_requested.set)
    mock_query.get_exec_config.return_value = replace(remote_config, extract_file=extract_file, remote_server=remote)

    assert qe_with_queue.execute() == (-1, None)
    assert not extract_file.exists()
    assert any(m.endswith(" - Extraction stopped") for m in _messages(qe_with_queue))
    qe_with_queue.user_ctx.user_logs.insert_exec.assert_not_called()
