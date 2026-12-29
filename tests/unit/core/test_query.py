"""
Tests for Pytre/sql_query/query.py
"""

from typing import cast
from unittest.mock import Mock

import pytest

from Pytre_Core.context import AppContext, AppMode, UserContext
from Pytre_Core.formats import CsvFormat, DisplayFormat
from Pytre_Core.remote_address import RemoteAddress
from Pytre_Core.remotes import Remote, RemoteServer
from Pytre_Core.sql_query.execute_config import RemoteExecuteCfg
from Pytre_Core.sql_query.query import Query

# ================================================================================
# Fixtures
# ================================================================================


@pytest.fixture
def mock_settings():
    """Mock Settings for AppContext"""
    return Mock()


@pytest.fixture
def mock_user():
    """Mock current user for SqlParam/SqlParameters"""
    mock = Mock()
    return mock


@pytest.fixture
def mock_user_prefs():
    """Mock UserPrefs for CmdBuilder and UserContext.display_format"""
    prefs = Mock()
    prefs.display_format = DisplayFormat()
    return prefs


@pytest.fixture
def mock_app_ctx(mock_settings):
    """Mock AppContext for Query/QueryExecute"""
    ctx = Mock()
    ctx.settings = mock_settings
    ctx.servers = Mock()
    ctx.servers.servers_dict = {}
    return ctx


@pytest.fixture
def mock_user_ctx(mock_user, mock_user_prefs):
    """Mock UserContext for Query/QueryExecute"""
    ctx = Mock()
    ctx.user = mock_user
    ctx.user_prefs = mock_user_prefs
    ctx.display_format = mock_user_prefs.display_format
    return ctx


@pytest.fixture
def sample_sql_file(tmp_path):
    """Create a sample SQL query file"""
    sql_file = tmp_path / "test_query.sql"
    content = """/* Infos requête
Code : TEST_QUERY
Description : Test Query for Unit Tests
Hide : 0
Servers : TEST_SERVER
*/

DECLARE
@param1 as int = 100,        -- Integer parameter
@param2 as nvarchar(50) = 'test',  -- String parameter
@param3 as date = '2025-01-01'     -- Date parameter
;

SELECT
    col1,
    col2
FROM test_table
WHERE id = @param1
    AND name = @param2
    AND date_field = @param3
"""
    sql_file.write_text(content, encoding="utf-8")
    return sql_file


# ================================================================================
# Query Class Tests (Basic Initialization)
# ================================================================================


@pytest.mark.unit
def test_query_initialization(mock_app_ctx, mock_user_ctx, sample_sql_file):
    """Query should initialize from SQL file"""
    query = Query(mock_app_ctx, mock_user_ctx, sample_sql_file)

    assert query.filename == sample_sql_file
    assert query.name == "TEST_QUERY"
    assert query.file_id == "test_query"  # filename stem - independent of the code: header
    assert query.description == "Test Query for Unit Tests"
    assert query.hide == 0


@pytest.mark.unit
def test_query_hide_level(mock_app_ctx, mock_user_ctx, tmp_path):
    """Query should parse hide level correctly"""
    sql_file = tmp_path / "hidden.sql"
    content = """/* Infos requête
Code : HIDDEN
Hide : 2
*/
SELECT * FROM table"""
    sql_file.write_text(content, encoding="utf-8")

    query = Query(mock_app_ctx, mock_user_ctx, sql_file)

    assert query.hide == 2
    assert "(**)" in query.description  # Stars in description


@pytest.mark.unit
def test_query_serialize_deserialize(mock_app_ctx, mock_user_ctx, sample_sql_file):
    """Query should serialize and deserialize correctly"""
    query1 = Query(mock_app_ctx, mock_user_ctx, sample_sql_file)

    # Serialize
    data = query1.serialize()

    # Deserialize
    query2 = Query.deserialize(mock_app_ctx, mock_user_ctx, data)

    assert query2.name == query1.name
    assert query2.description == query1.description
    assert query2.filename == query1.filename


@pytest.mark.unit
def test_query_in_client_mode_has_no_local_servers(mock_user_ctx, tmp_path):
    """CLIENT mode has no KeePass database: a query without a servers header must not look up local servers
    (a real AppContext raises on any access to them)"""
    sql_file = tmp_path / "no_servers.sql"
    sql_file.write_text("/* Infos requête\nCode : Q\n*/\nSELECT 1", encoding="utf-8")

    query = Query(AppContext(mode=AppMode.CLIENT), mock_user_ctx, sql_file)

    assert query.servers_id == []


@pytest.mark.unit
def test_query_without_servers_header_defaults_to_all_local_servers(mock_app_ctx, mock_user_ctx, tmp_path):
    mock_app_ctx.servers.servers_dict = {"SRV1": Mock(), "SRV2": Mock()}
    sql_file = tmp_path / "no_servers.sql"
    sql_file.write_text("/* Infos requête\nCode : Q\n*/\nSELECT 1", encoding="utf-8")

    query = Query(mock_app_ctx, mock_user_ctx, sql_file)

    assert query.servers_id == ["SRV1", "SRV2"]


@pytest.mark.unit
def test_query_parameters_use_user_ctx_display_format(mock_app_ctx, mock_user_ctx, sample_sql_file):
    """Parameters are rendered with the user context's display format"""
    mock_user_ctx.display_format = DisplayFormat(date_format="%Y-%m-%d")

    query = Query(mock_app_ctx, mock_user_ctx, sample_sql_file)

    assert query.display_format == DisplayFormat(date_format="%Y-%m-%d")
    assert query.parameters.params["@param3"].display_value == "2025-01-01"


@pytest.mark.unit
def test_query_deserialize_uses_serialized_display_format(mock_app_ctx, mock_user_ctx, sample_sql_file):
    """display_params are parsed with the format they were rendered with,
    even if the deserializing user context uses another one"""
    mock_user_ctx.display_format = DisplayFormat(date_format="%m/%d/%Y")
    query1 = Query(mock_app_ctx, mock_user_ctx, sample_sql_file)
    query1.set_display_values({"@param3": "03/10/2025"})  # 10 March in %m/%d/%Y
    data = query1.serialize()

    mock_user_ctx.display_format = DisplayFormat(date_format="%d/%m/%Y")  # would read 3 October
    query2 = Query.deserialize(mock_app_ctx, mock_user_ctx, data)

    assert data["display_format"] == {"date_format": "%m/%d/%Y", "decimal_separator": "."}
    assert query2.display_format == DisplayFormat(date_format="%m/%d/%Y")
    assert query2.parameters.params["@param3"].value_cmd == "2025-03-10"


@pytest.mark.unit
def test_query_deserialize_keeps_the_thousands_separator_and_ignores_an_unknown_key(
    mock_app_ctx, mock_user_ctx, sample_sql_file
):
    """A query sent back by a remote of a later version, its display format holding a key unknown here"""
    mock_user_ctx.display_format = DisplayFormat(thousands_separator=" ", decimal_separator=",")
    data = Query(mock_app_ctx, mock_user_ctx, sample_sql_file).serialize()
    data["display_format"]["grouping"] = "3"

    query = Query.deserialize(mock_app_ctx, mock_user_ctx, data)

    assert query.display_format == mock_user_ctx.display_format


# ================================================================================
# Query.remote_server - serialize / deserialize
# ================================================================================


@pytest.fixture
def remote_server() -> RemoteServer:
    address = RemoteAddress(url="http://example.com", port=8000, username="alice")
    return RemoteServer(id="SRV1", description="Remote Server 1", remote=Remote(None, address))


@pytest.mark.unit
def test_query_serialize_includes_remote_when_set(mock_app_ctx, mock_user_ctx, sample_sql_file, remote_server):
    query = Query(mock_app_ctx, mock_user_ctx, sample_sql_file)
    query.remote_server = remote_server

    data = query.serialize()

    assert data["remote_server"] == remote_server.serialize()


@pytest.mark.unit
def test_query_serialize_remote_is_none_when_local(mock_app_ctx, mock_user_ctx, sample_sql_file):
    query = Query(mock_app_ctx, mock_user_ctx, sample_sql_file)

    data = query.serialize()

    assert data["remote_server"] is None


@pytest.mark.unit
def test_query_deserialize_restores_remote_from_data(mock_app_ctx, mock_user_ctx, sample_sql_file, remote_server):
    """The 'execution round-trip' use case (multiprocessing queue): the Query being
    serialized already has .remote_server set, so data["remote_server"] carries it correctly."""
    query1 = Query(mock_app_ctx, mock_user_ctx, sample_sql_file)
    query1.remote_server = remote_server
    data = query1.serialize()

    query2 = Query.deserialize(mock_app_ctx, mock_user_ctx, data)

    assert query2.remote_server is not None
    assert query2.remote_server.id_on_remote == remote_server.id_on_remote
    # description itself isn't compared: from_dict() always fills a blank description with
    # a "host:port" fallback by design (see RemoteAddress), so it won't match the original "".
    assert query2.remote_server.address.url == remote_server.address.url
    assert query2.remote_server.address.port == remote_server.address.port
    assert query2.remote_server.address.username == remote_server.address.username


@pytest.mark.unit
def test_query_deserialize_uses_explicit_remote_override(mock_app_ctx, mock_user_ctx, sample_sql_file, remote_server):
    """The 'display' use case: data['remote_server'] is None (Pytre_Server never sets it on its
    own Query objects), but the caller - who just fetched this query from that remote -
    passes it explicitly instead."""
    query1 = Query(mock_app_ctx, mock_user_ctx, sample_sql_file)
    data = query1.serialize()
    assert data["remote_server"] is None  # confirms this really is the "server never set it" case

    query2 = Query.deserialize(mock_app_ctx, mock_user_ctx, data, remote_server=remote_server)

    assert query2.remote_server is remote_server


@pytest.mark.unit
def test_query_deserialize_without_remote_stays_local(mock_app_ctx, mock_user_ctx, sample_sql_file):
    query1 = Query(mock_app_ctx, mock_user_ctx, sample_sql_file)
    data = query1.serialize()

    query2 = Query.deserialize(mock_app_ctx, mock_user_ctx, data)

    assert query2.remote_server is None


@pytest.fixture
def user_info_sql_file(tmp_path):
    """Query with a parameter resolved through USER_INFO(dept)"""
    sql_file = tmp_path / "user_info_query.sql"
    sql_file.write_text(
        """/* Infos requête
Code : USER_INFO_QUERY
Description : Query using USER_INFO
Hide : 0
Servers : TEST_SERVER
*/

DECLARE
@dept as nvarchar(50) = ''  -- Department|USER_INFO(dept)
;

SELECT col1 FROM test_table WHERE dept = @dept
""",
        encoding="utf-8",
    )
    return sql_file


def _user_ctx_knowing_dept(mock_user_prefs, dept: str) -> UserContext:
    """Real UserContext (so with_remote_user_infos() really runs) whose local user answers `dept` to USER_INFO"""
    local_user = Mock()
    local_user.user_info = Mock(return_value=dept)
    ctx = UserContext(Mock(), user_override=local_user)
    ctx._base = Mock(user_prefs=mock_user_prefs)  # prefs are provided by the base context
    return ctx


def _user_info_mock(ctx: UserContext) -> Mock:
    """The Mock behind ctx.user.user_info, to assert on how the local user was consulted"""
    return cast(Mock, ctx.user).user_info


@pytest.mark.unit
def test_query_deserialize_rebuilds_user_from_remote_user_infos(
    mock_app_ctx, mock_user_prefs, user_info_sql_file, remote_server
):
    """Execution round-trip: the process deserializing the query runs with the *local* user, which doesn't
    know the remote's custom attribute. USER_INFO(dept) must resolve against the remote's user_infos carried
    by data["remote_server"], not the local user."""
    remote_server.remote.user_infos = {"username": "alice", "attribs_cust": {"dept": "IT"}}
    query1 = Query(mock_app_ctx, _user_ctx_knowing_dept(mock_user_prefs, "IT"), user_info_sql_file)
    query1.remote_server = remote_server
    data = query1.serialize()

    local_ctx = _user_ctx_knowing_dept(mock_user_prefs, "")  # local user has no "dept"
    query2 = Query.deserialize(mock_app_ctx, local_ctx, data)

    assert query2.user_ctx is not local_ctx
    assert query2.user_ctx.user.user_info("dept") == "IT"
    assert query2.parameters.params["@dept"].display_value == "IT"
    _user_info_mock(local_ctx).assert_not_called()


@pytest.mark.unit
def test_query_deserialize_with_explicit_remote_server_uses_its_user_infos(
    mock_app_ctx, mock_user_prefs, user_info_sql_file, remote_server
):
    """Loader use case: the Query comes from a server (data["remote_server"] is None) and the caller
    passes the RemoteServer explicitly - USER_INFO must still resolve against that remote's user_infos."""
    remote_server.remote.user_infos = {"username": "alice", "attribs_cust": {"dept": "IT"}}
    data = Query(mock_app_ctx, _user_ctx_knowing_dept(mock_user_prefs, "IT"), user_info_sql_file).serialize()
    assert data["remote_server"] is None

    local_ctx = _user_ctx_knowing_dept(mock_user_prefs, "")  # local user has no "dept"
    query = Query.deserialize(mock_app_ctx, local_ctx, data, remote_server=remote_server)

    assert query.user_ctx is not local_ctx
    assert query.user_ctx.user_prefs is local_ctx.user_prefs  # shared, not reloaded
    assert query.parameters.params["@dept"].display_value == "IT"
    _user_info_mock(local_ctx).assert_not_called()


@pytest.mark.unit
def test_query_deserialize_without_user_infos_keeps_given_user_ctx(
    mock_app_ctx, mock_user_prefs, user_info_sql_file, remote_server
):
    remote_server.remote.user_infos = None
    query1 = Query(mock_app_ctx, _user_ctx_knowing_dept(mock_user_prefs, "IT"), user_info_sql_file)
    query1.remote_server = remote_server
    data = query1.serialize()

    local_ctx = _user_ctx_knowing_dept(mock_user_prefs, "IT")
    query2 = Query.deserialize(mock_app_ctx, local_ctx, data)

    assert query2.user_ctx is local_ctx


# ================================================================================
# Query Class Tests
# ================================================================================


@pytest.mark.unit
def test_query_initialization_with_file(mock_app_ctx, mock_user_ctx, tmp_path):
    """Query should initialize from SQL file"""
    sql_file = tmp_path / "test_query.sql"
    content = """
/*
code : TEST_QUERY
description : Test query description
*/

DECLARE @param as int = 10  -- Test param

SELECT @param as value
"""
    sql_file.write_text(content)

    query = Query(mock_app_ctx, mock_user_ctx, source=sql_file)

    assert query.filename == sql_file
    assert query.name == "TEST_QUERY"
    assert query.description == "Test query description"
    assert query.file_content == content


@pytest.mark.unit
def test_query_set_hide_level_valid():
    """Query should parse hide level from infos"""
    query = Query.__new__(Query)
    query.infos = {"hide": "2"}

    result = query._set_hide_level()

    assert result == 2


@pytest.mark.unit
def test_query_set_hide_level_invalid():
    """Query should default to 0 for invalid hide level"""
    query = Query.__new__(Query)
    query.infos = {"hide": "invalid"}

    result = query._set_hide_level()

    assert result == 0


@pytest.mark.unit
def test_query_set_hide_level_missing():
    """Query should default to 0 for missing hide level"""
    query = Query.__new__(Query)
    query.infos = {}

    result = query._set_hide_level()

    assert result == 0


@pytest.mark.unit
def test_query_set_description_no_hide():
    """Query should return description without hide prefix"""
    query = Query.__new__(Query)
    query.infos = {"description": "Test description"}
    query.hide = 0

    result = query._set_description()

    assert result == "Test description"


@pytest.mark.unit
def test_query_set_description_with_hide():
    """Query should prepend asterisks to description when hide level set"""
    query = Query.__new__(Query)
    query.infos = {"description": "Test description"}
    query.hide = 3

    result = query._set_description()

    assert result == "(***) Test description"


# ================================================================================
# Query Wrapper Methods Tests
# ================================================================================


@pytest.mark.unit
def test_query_get_cmd_for_debug(mock_app_ctx, mock_user_ctx, tmp_path):
    """Query should return debug command"""
    sql_file = tmp_path / "test.sql"
    content = """/*
code: TEST
*/

DECLARE
@param as int = 42  -- Parameter
;

SELECT @param
"""
    sql_file.write_text(content)

    query = Query(mock_app_ctx, mock_user_ctx, sql_file)
    result = query.get_cmd_for_debug()

    assert isinstance(result, str)
    assert "SELECT" in result
    assert "42" in result


@pytest.mark.unit
def test_query_update_values(mock_app_ctx, mock_user_ctx, tmp_path):
    """Query should update parameter values"""
    sql_file = tmp_path / "test.sql"
    content = """DECLARE
@param as int = 10  -- Parameter
;

SELECT @param
"""
    sql_file.write_text(content)

    query = Query(mock_app_ctx, mock_user_ctx, sql_file)

    # Change parameter value
    query.parameters.params["@param"].display_value = "20"

    # Update
    result = query.update_values()

    assert result is True
    assert query.parameters.params["@param"].value_cmd == 20


@pytest.mark.unit
def test_query_set_display_values_updates_and_validates(mock_app_ctx, mock_user_ctx, tmp_path):
    """Query.set_display_values should set display values and update computed values"""
    sql_file = tmp_path / "test.sql"
    content = """DECLARE
@param as int = 10  -- Parameter
;

SELECT @param
"""
    sql_file.write_text(content)

    query = Query(mock_app_ctx, mock_user_ctx, sql_file)
    query.set_display_values({"@param": "20"})

    assert query.parameters.params["@param"].display_value == "20"
    assert query.parameters.params["@param"].value_cmd == 20
    assert query.values_ok() is True


@pytest.mark.unit
def test_query_set_display_values_raises_keyerror_for_unknown_param(mock_app_ctx, mock_user_ctx, tmp_path):
    """Query.set_display_values should raise KeyError for a param that does not exist"""
    sql_file = tmp_path / "test.sql"
    content = """DECLARE
@param as int = 10  -- Parameter
;

SELECT @param
"""
    sql_file.write_text(content)

    query = Query(mock_app_ctx, mock_user_ctx, sql_file)

    with pytest.raises(KeyError):
        query.set_display_values({"@unknown": "1"})


@pytest.mark.unit
def test_query_set_display_values_raises_valueerror_for_invalid_value(mock_app_ctx, mock_user_ctx, tmp_path):
    """Query.set_display_values should raise ValueError for an invalid mandatory value"""
    sql_file = tmp_path / "test.sql"
    content = """DECLARE
@param as nvarchar(50) = 'test'  -- Mandatory parameter
;

SELECT @param
"""
    sql_file.write_text(content)

    query = Query(mock_app_ctx, mock_user_ctx, sql_file)

    with pytest.raises(ValueError, match="required parameter"):
        query.set_display_values({"@param": ""})


@pytest.mark.unit
def test_query_values_ok(mock_app_ctx, mock_user_ctx, tmp_path):
    """Query should validate parameter values"""
    sql_file = tmp_path / "test.sql"
    content = """DECLARE
@param as int = 10  -- Parameter
;

SELECT @param
"""
    sql_file.write_text(content)

    query = Query(mock_app_ctx, mock_user_ctx, sql_file)

    # Validation should pass with default values
    result = query.values_ok()

    assert result is True


@pytest.mark.unit
def test_query_get_exec_config_with_server_id(mock_app_ctx, mock_user_ctx, tmp_path):
    """Query should generate execution config with specified server"""
    sql_file = tmp_path / "test.sql"
    content = """DECLARE
@param as int = 10  -- Parameter
;

SELECT @param
"""
    sql_file.write_text(content)

    query = Query(mock_app_ctx, mock_user_ctx, sql_file)
    config = query.get_exec_config(server_id="TEST_SERVER", file_output=False)

    assert config.server_id == "TEST_SERVER"
    assert config.query_id == sql_file.stem
    assert isinstance(config.cmd_template, str)


@pytest.mark.unit
def test_query_get_exec_config_remote_splits_query_id_from_remote_query_id(
    mock_app_ctx, mock_user_ctx, sample_sql_file, remote_server
):
    """Regression: query_id (Query.name, display label - extract filename/UserLogs) and
    remote_query_id (Query.file_id, collision-proof wire id) must stay independent - sample_sql_file
    deliberately has a code: header ("TEST_QUERY") that differs from its filename stem
    ("test_query"), so a bug conflating the two would be caught here."""
    query = Query(mock_app_ctx, mock_user_ctx, sample_sql_file)
    query.remote_server = remote_server

    config = query.get_exec_config(file_output=False)

    assert isinstance(config, RemoteExecuteCfg)
    assert config.query_id == "TEST_QUERY"
    assert config.remote_query_id == "test_query"


@pytest.mark.unit
@pytest.mark.parametrize("remote", [False, True], ids=["local", "remote"])
def test_query_get_exec_config_carries_the_csv_format_given(
    mock_app_ctx, mock_user_ctx, sample_sql_file, remote_server, remote
):
    query = Query(mock_app_ctx, mock_user_ctx, sample_sql_file)
    if remote:
        query.remote_server = remote_server
    csv_format = CsvFormat(delimiter="|", encoding="latin-1")

    assert query.get_exec_config(file_output=False, csv_format=csv_format).csv_format == csv_format


@pytest.mark.unit
def test_query_get_exec_config_without_csv_format_uses_the_standard_one(mock_app_ctx, mock_user_ctx, sample_sql_file):
    """As the server asks for it, writing no csv file"""
    query = Query(mock_app_ctx, mock_user_ctx, sample_sql_file)

    assert query.get_exec_config(file_output=False).csv_format == CsvFormat()
