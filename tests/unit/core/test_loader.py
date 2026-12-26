"""
Tests for Pytre/sql_query/loader.py
"""

import logging
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest

import Pytre_Core.i18n as i18n
import Pytre_Core.sql_query.loader as loader
from Pytre_Core.context import UserContext
from Pytre_Core.i18n import N_, translatable_err
from Pytre_Core.remote_address import RemoteAddress
from Pytre_Core.remote_http import RemoteRequestError
from Pytre_Core.remotes import Remote, RemoteServer
from Pytre_Core.sql_query.loader import (
    QueryBuildError,
    QuerySource,
    _is_query_authorized,
    build_queries_from_parsers,
    build_queries_from_remote,
    filter_queries,
    load_files,
    load_local_queries,
    load_remote_queries,
    orphan_queries,
)
from Pytre_Core.sql_query.query import Query
from Pytre_Core.user_prefs import DisplayFormat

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


# ================================================================================
# load_local_queries / filter_queries / orphan_queries Tests
# ================================================================================


@pytest.mark.unit
def test_load_local_queries_gives_the_error_of_a_nonexistent_folder(mock_app_ctx, mock_user_ctx):
    load = load_local_queries(mock_app_ctx, mock_user_ctx, Path("/nonexistent/folder"))

    assert load.queries == []
    [error] = load.errors
    assert isinstance(error, ValueError)
    assert "wasn't found" in str(error)


@pytest.mark.unit
def test_load_local_queries_never_raises(mock_app_ctx, mock_user_ctx, tmp_path, monkeypatch):
    """A caller waiting for it in another thread must always get an answer"""

    def boom(*_args):
        raise RuntimeError("boom")

    monkeypatch.setattr(loader, "build_queries_from_parsers", boom)

    load = load_local_queries(mock_app_ctx, mock_user_ctx, tmp_path)

    assert load.queries == []
    [error] = load.errors
    assert isinstance(error, RuntimeError)
    assert str(error) == "boom"


@pytest.mark.unit
def test_load_local_queries_collects_and_sorts(mock_app_ctx, mock_user_ctx, tmp_path):
    for name, code in [("b", "BQUERY"), ("a", "AQUERY")]:
        (tmp_path / f"{name}.sql").write_text(f"/*\ncode: {code}\n*/\nSELECT 1")

    load = load_local_queries(mock_app_ctx, mock_user_ctx, tmp_path)

    assert load.errors == []
    assert [q.name for q in load.queries] == ["AQUERY", "BQUERY"]


@pytest.mark.unit
def test_load_local_queries_collects_errors_without_blocking(mock_app_ctx, mock_user_ctx, tmp_path):
    (tmp_path / "good.sql").write_text("/*\ncode: GOOD\n*/\nSELECT 1")
    (tmp_path / "bad.sql").write_text("/*\ncode: BAD\n*/\nDECLARE\n@!X as int = 1  -- Desc|ENTRY\n;\nSELECT 1")

    load = load_local_queries(mock_app_ctx, mock_user_ctx, tmp_path)

    assert len(load.queries) == 1
    assert load.queries[0].name == "GOOD"
    [error] = load.errors
    assert isinstance(error, QueryBuildError)
    assert error.src_id == "bad.sql"


@pytest.mark.unit
def test_load_local_queries_logs_the_queries_failing_to_build(mock_app_ctx, mock_user_ctx, tmp_path, caplog):
    """Each error logged in English, the client translating it to show it: build_queries_from_parsers() leaves the
    log to its caller"""
    (tmp_path / "bad.sql").write_text("/*\ncode: BAD\n*/\nDECLARE\n@!X as int = 1  -- Desc|ENTRY\n;\nSELECT 1")

    with caplog.at_level(logging.WARNING):
        load = load_local_queries(mock_app_ctx, mock_user_ctx, tmp_path)

    [error] = load.errors
    assert str(error).startswith("Error creating the query of 'bad.sql': ValueError, ")
    assert [record.getMessage() for record in caplog.records] == [str(error)]


@pytest.mark.unit
def test_filter_queries_returns_empty_if_server_unknown(mock_app_ctx):
    servers_obj = Mock()
    servers_obj.servers_dict = {}
    user = Mock(admin=False, groups=["all"], no_all_group=False)

    result = filter_queries(servers_obj, [], "UNKNOWN", user)

    assert result == []


@pytest.mark.unit
def test_filter_queries_denies_user_without_matching_server_group():
    servers_obj = Mock()
    server = Mock(grp_authorized=["restricted"])
    servers_obj.servers_dict = {"SRV1": server}
    user = Mock(admin=False, groups=["all"], no_all_group=False)

    result = filter_queries(servers_obj, [], "SRV1", user)

    assert result == []


@pytest.mark.unit
def test_filter_queries_admin_bypasses_group_checks():
    servers_obj = Mock()
    server = Mock(grp_authorized=["restricted"])
    servers_obj.servers_dict = {"SRV1": server}
    user = Mock(admin=True, groups=["all"], no_all_group=False)

    query = Mock(servers_id=["SRV1"], grp_authorized=["restricted"], hide=0)

    result = filter_queries(servers_obj, [query], "SRV1", user)

    assert result == [query]


@pytest.mark.unit
def test_filter_queries_skips_query_not_for_server():
    servers_obj = Mock()
    server = Mock(grp_authorized=[])
    servers_obj.servers_dict = {"SRV1": server}
    user = Mock(admin=False, groups=["all"], no_all_group=False)

    query = Mock(servers_id=["OTHER_SERVER"], grp_authorized=[], hide=0)

    result = filter_queries(servers_obj, [query], "SRV1", user)

    assert result == []


@pytest.mark.unit
def test_filter_queries_respects_hide_level_for_non_admin():
    servers_obj = Mock()
    server = Mock(grp_authorized=[])
    servers_obj.servers_dict = {"SRV1": server}
    user = Mock(admin=False, groups=["all"], no_all_group=False)

    hidden_query = Mock(servers_id=["SRV1"], grp_authorized=[], hide=1)

    result = filter_queries(servers_obj, [hidden_query], "SRV1", user)

    assert result == []


@pytest.mark.unit
def test_filter_queries_admin_sees_hide_level_1_but_not_2():
    servers_obj = Mock()
    server = Mock(grp_authorized=[])
    servers_obj.servers_dict = {"SRV1": server}
    user = Mock(admin=True, groups=["all"], no_all_group=False)

    hide1 = Mock(servers_id=["SRV1"], grp_authorized=[], hide=1)
    hide2 = Mock(servers_id=["SRV1"], grp_authorized=[], hide=2)

    result = filter_queries(servers_obj, [hide1, hide2], "SRV1", user)

    assert result == [hide1]


@pytest.mark.unit
@pytest.mark.parametrize(
    "query_groups, user_groups, no_all_group, admin, expected",
    [
        ([], ["all", "finance"], False, False, True),
        ([], ["finance"], True, False, False),
        (["all"], ["all", "finance"], False, False, True),
        (["all"], ["finance"], True, False, False),
        (["finance"], ["all", "finance"], False, False, True),
        (["finance"], ["finance"], True, False, True),
        (["hr"], ["all", "finance"], False, False, False),
        (["hr"], ["finance"], True, False, False),
        ([], [], True, True, True),
        (["hr"], ["finance"], True, True, True),
    ],
    ids=[
        "no-group-query/regular-user",
        "no-group-query/groups-only-user",
        "all-query/regular-user",
        "all-query/groups-only-user",
        "own-group/regular-user",
        "own-group/groups-only-user",
        "other-group/regular-user",
        "other-group/groups-only-user",
        "no-group-query/admin",
        "other-group/admin",
    ],
)
def test_is_query_authorized(query_groups, user_groups, no_all_group, admin, expected):
    query = Mock(grp_authorized=query_groups)
    user = Mock(admin=admin, groups=user_groups, no_all_group=no_all_group)

    assert _is_query_authorized(query, user) is expected


@pytest.mark.unit
def test_filter_queries_hides_queries_without_groups_from_a_groups_only_user():
    """A user excluded from the "all" group only gets queries shared with one of their own groups"""
    servers_obj = Mock()
    servers_obj.servers_dict = {"SRV1": Mock(grp_authorized=[])}
    no_group = Mock(servers_id=["SRV1"], grp_authorized=[], hide=0)
    for_all = Mock(servers_id=["SRV1"], grp_authorized=["all"], hide=0)
    for_finance = Mock(servers_id=["SRV1"], grp_authorized=["finance"], hide=0)
    queries: list[Query] = [no_group, for_all, for_finance]

    regular_user = Mock(admin=False, groups=["all", "finance"], no_all_group=False)
    groups_only_user = Mock(admin=False, groups=["finance"], no_all_group=True)

    assert filter_queries(servers_obj, queries, "SRV1", regular_user) == queries
    assert filter_queries(servers_obj, queries, "SRV1", groups_only_user) == [for_finance]


@pytest.mark.unit
def test_orphan_queries_raises_for_nonexistent_folder(mock_app_ctx, mock_user_ctx):
    with pytest.raises(ValueError, match="wasn't found"):
        orphan_queries(mock_app_ctx, mock_user_ctx, Path("/nonexistent/folder"))


@pytest.mark.unit
def test_orphan_queries_identifies_files_with_no_matching_server(mock_app_ctx, mock_user_ctx, tmp_path):
    (tmp_path / "orphan.sql").write_text("/*\ncode: ORPHAN\nservers: NONEXISTENT_SERVER\n*/\nSELECT 1")

    orphans = orphan_queries(mock_app_ctx, mock_user_ctx, tmp_path)

    assert len(orphans) == 1
    assert orphans[0].name == "orphan.sql"


@pytest.mark.unit
def test_orphan_queries_ignores_files_with_matching_server(mock_app_ctx, mock_user_ctx, tmp_path):
    mock_app_ctx.servers.servers_dict = {"srv1": Mock()}
    (tmp_path / "ok.sql").write_text("/*\ncode: OK\nservers: srv1\n*/\nSELECT 1")

    orphans = orphan_queries(mock_app_ctx, mock_user_ctx, tmp_path)

    assert orphans == []


@pytest.mark.unit
def test_orphan_queries_ignores_unexpected_errors(mock_app_ctx, mock_user_ctx, tmp_path):
    """A file that can't even be parsed as a query should be logged and skipped, not raised"""
    weird = tmp_path / "weird.sql"
    weird.mkdir()  # a directory named *.sql - IsADirectoryError when FileParser tries to read it

    orphans = orphan_queries(mock_app_ctx, mock_user_ctx, tmp_path)

    assert orphans == []


@pytest.mark.unit
def test_load_local_queries_collects_unexpected_errors(mock_app_ctx, mock_user_ctx, tmp_path):
    """A file that can't even be parsed as a query should end up in errors, not raised"""
    weird = tmp_path / "weird.sql"
    weird.mkdir()

    load = load_local_queries(mock_app_ctx, mock_user_ctx, tmp_path)

    assert load.queries == []
    [error] = load.errors
    assert "weird.sql" in str(error)


# ================================================================================
# load_files / build_queries Tests
# ================================================================================


@pytest.mark.unit
def test_load_files_raises_for_nonexistent_folder():
    with pytest.raises(ValueError, match="wasn't found"):
        load_files(Path("/nonexistent/folder"))


@pytest.mark.unit
def test_load_files_collects_parsers(tmp_path):
    (tmp_path / "a.sql").write_text("/*\ncode: AQUERY\n*/\nSELECT 1")
    (tmp_path / "b.sql").write_text("/*\ncode: BQUERY\n*/\nSELECT 2")

    parsers, errors = load_files(tmp_path)

    assert errors == []
    assert {p.filename.name for p in parsers} == {"a.sql", "b.sql"}


@pytest.mark.unit
def test_load_files_collects_errors_without_blocking(tmp_path):
    (tmp_path / "good.sql").write_text("/*\ncode: GOOD\n*/\nSELECT 1")
    weird = tmp_path / "weird.sql"
    weird.mkdir()  # a directory named *.sql - FileParser fails to read it

    parsers, errors = load_files(tmp_path)

    assert len(parsers) == 1
    assert parsers[0].filename.name == "good.sql"
    [error] = errors
    assert str(error).startswith("Error loading 'weird.sql': ")


@pytest.mark.unit
def test_build_queries_collects_and_sorts(mock_app_ctx, mock_user_ctx, tmp_path):
    for name, code in [("b", "BQUERY"), ("a", "AQUERY")]:
        (tmp_path / f"{name}.sql").write_text(f"/*\ncode: {code}\n*/\nSELECT 1")
    parsers, _ = load_files(tmp_path)

    queries, errors = build_queries_from_parsers(mock_app_ctx, mock_user_ctx, parsers)

    assert errors == []
    assert [q.name for q in queries] == ["AQUERY", "BQUERY"]


@pytest.mark.unit
def test_build_queries_collects_errors_without_blocking(mock_app_ctx, mock_user_ctx, tmp_path, caplog):
    (tmp_path / "good.sql").write_text("/*\ncode: GOOD\n*/\nSELECT 1")
    (tmp_path / "bad.sql").write_text("/*\ncode: BAD\n*/\nDECLARE\n@!X as int = 1  -- Desc|ENTRY\n;\nSELECT 1")
    parsers, _ = load_files(tmp_path)

    with caplog.at_level(logging.WARNING):
        queries, errors = build_queries_from_parsers(mock_app_ctx, mock_user_ctx, parsers)

    assert len(queries) == 1
    assert queries[0].name == "GOOD"
    [error] = errors
    assert (error.src_type, error.src_id) == (QuerySource.FILE, "bad.sql")
    assert error.cause.startswith("ValueError, ")
    assert caplog.records == []  # logged by its caller, which knows for whom it was built


@pytest.mark.unit
@pytest.mark.parametrize("src_type, kind", [(QuerySource.FILE, "query"), (QuerySource.REMOTE, "remote query")])
def test_a_build_error_reads_as_the_error_given_to_the_client(src_type, kind):
    error = QueryBuildError(src_type=src_type, src_id="ventes", error=ValueError("boom"))

    assert str(error) == f"Error creating the {kind} of 'ventes': ValueError, boom"


@pytest.mark.unit
def test_a_build_error_keeps_the_error_of_the_query_and_its_cause_in_english():
    """The cause groups the queries failing for the same reason in the logs of the server"""
    cause = ValueError("required parameter for @site")
    error = QueryBuildError(src_type=QuerySource.FILE, src_id="ventes.sql", error=cause)

    assert error.error is cause
    assert error.cause == "ValueError, required parameter for @site"


@pytest.mark.unit
def test_build_queries_computes_fresh_values_per_user_ctx(mock_app_ctx, tmp_path):
    """Reusing the same cached FileParser list across different user_ctx must not leak
    parameter state between them - the whole point of splitting load_files (cacheable,
    disk I/O only) from build_queries (per-request, per-user construction)."""
    (tmp_path / "q.sql").write_text(
        "/*\ncode: Q\n*/\nDECLARE\n@USER as nvarchar(20) = '' -- Desc|USER_INFO(x3_id)\n;\nSELECT @USER"
    )
    parsers, load_errors = load_files(tmp_path)
    assert load_errors == []

    user_a = Mock(attribs_cust={"x3_id": "USER_A"})
    user_a.user_info = Mock(return_value="USER_A")
    user_ctx_a = Mock(user=user_a, user_prefs=Mock(), display_format=DisplayFormat())

    user_b = Mock(attribs_cust={"x3_id": "USER_B"})
    user_b.user_info = Mock(return_value="USER_B")
    user_ctx_b = Mock(user=user_b, user_prefs=Mock(), display_format=DisplayFormat())

    queries_a, _ = build_queries_from_parsers(mock_app_ctx, user_ctx_a, parsers)
    queries_b, _ = build_queries_from_parsers(mock_app_ctx, user_ctx_b, parsers)

    assert queries_a[0].parameters.params["@USER"].display_value == "USER_A"
    assert queries_b[0].parameters.params["@USER"].display_value == "USER_B"


# ================================================================================
# build_queries_from_remote_server Tests
# ================================================================================


@pytest.fixture
def remote_server() -> RemoteServer:
    address = RemoteAddress(url="http://example.com", port=8000, username="alice")
    return RemoteServer(id="REMOTE_SRV", description="Remote Server", remote=Remote(None, address))


@pytest.mark.unit
def test_build_queries_from_remote_empty_when_no_serialized_queries(mock_app_ctx, mock_user_ctx, remote_server):
    queries, errors = build_queries_from_remote(mock_app_ctx, mock_user_ctx, remote_server)

    assert queries == []
    assert errors == []


_USER_INFO_QUERY = """/* Infos requête
Code : USER_INFO_QUERY
Hide : 0
*/

DECLARE
@dept as nvarchar(50) = ''  -- Department|USER_INFO(dept)
;

SELECT 1
"""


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


def _serialize_user_info_query_into(remote_server, mock_app_ctx, builder_ctx, tmp_path):
    """Builds the query with `builder_ctx` (the "server", whose user knows dept) and serializes it into
    remote_server"""
    (tmp_path / "user_info_query.sql").write_text(_USER_INFO_QUERY, encoding="utf-8")
    server_load = load_local_queries(mock_app_ctx, builder_ctx, tmp_path)
    assert server_load.errors == []
    remote_server.serialized_queries = [q.serialize() for q in server_load.queries]


@pytest.mark.unit
def test_build_queries_from_remote_resolves_user_info_with_the_remote_user(
    mock_app_ctx, mock_user_prefs, remote_server, tmp_path
):
    """USER_INFO(dept) must be resolved with the user the remote knows (its user_infos), not the local one."""
    _serialize_user_info_query_into(
        remote_server, mock_app_ctx, _user_ctx_knowing_dept(mock_user_prefs, "IT"), tmp_path
    )
    remote_server.remote.user_infos = {"username": "alice", "attribs_cust": {"dept": "IT"}}
    local_ctx = _user_ctx_knowing_dept(mock_user_prefs, "")  # the local user has no "dept"

    queries, errors = build_queries_from_remote(mock_app_ctx, local_ctx, remote_server)

    assert errors == []
    assert queries[0].parameters.params["@dept"].display_value == "IT"
    _user_info_mock(local_ctx).assert_not_called()


@pytest.mark.unit
def test_build_queries_from_remote_collects_and_sorts(mock_app_ctx, mock_user_ctx, remote_server, tmp_path):
    for name, code in [("b", "BQUERY"), ("a", "AQUERY")]:
        (tmp_path / f"{name}.sql").write_text(f"/*\ncode: {code}\n*/\nSELECT 1")
    local_load = load_local_queries(mock_app_ctx, mock_user_ctx, tmp_path)
    assert local_load.errors == []
    remote_server.serialized_queries = [q.serialize() for q in local_load.queries]

    queries, errors = build_queries_from_remote(mock_app_ctx, mock_user_ctx, remote_server)

    assert errors == []
    assert [q.name for q in queries] == ["AQUERY", "BQUERY"]
    assert all(q.remote_server is remote_server for q in queries)


@pytest.mark.unit
def test_build_queries_from_remote_collects_errors_without_blocking(
    mock_app_ctx, mock_user_ctx, remote_server, tmp_path, caplog
):
    (tmp_path / "good.sql").write_text("/*\ncode: GOOD\n*/\nSELECT 1")
    local_load = load_local_queries(mock_app_ctx, mock_user_ctx, tmp_path)
    assert local_load.errors == []
    good_data = local_load.queries[0].serialize()
    bad_data = {"name": "BAD"}  # missing required keys - KeyError while deserializing
    remote_server.serialized_queries = [good_data, bad_data]

    with caplog.at_level(logging.WARNING):
        queries, errors = build_queries_from_remote(mock_app_ctx, mock_user_ctx, remote_server)

    assert len(queries) == 1
    assert queries[0].name == "GOOD"
    [error] = errors
    assert (error.src_type, error.src_id) == (QuerySource.REMOTE, remote_server.id_on_remote)
    assert error.cause.startswith("KeyError, ")
    assert caplog.records == []  # logged by its caller


# ================================================================================
# load_remote_queries Tests
# ================================================================================


def _serialized_queries(mock_app_ctx, mock_user_ctx, tmp_path, *codes: str) -> list[dict]:
    """Queries as a remote server serializes them, one per code"""
    for code in codes:
        (tmp_path / f"{code.lower()}.sql").write_text(f"/*\ncode: {code}\n*/\nSELECT 1")
    load = load_local_queries(mock_app_ctx, mock_user_ctx, tmp_path)
    assert load.errors == []
    return [q.serialize() for q in load.queries]


def _remote_answering(monkeypatch, remote_server: RemoteServer, serialized: list[dict]) -> list:
    """The remote server answers `serialized`, as RemoteServer.get_serialized_queries() on success. Returns the list
    of the display formats it was asked with."""
    calls: list = []

    def answer(display_format):
        calls.append(display_format)
        remote_server.last_error = None
        remote_server.serialized_queries = serialized
        return serialized

    monkeypatch.setattr(remote_server, "get_serialized_queries", answer)
    return calls


def _remote_failing(monkeypatch, remote_server: RemoteServer, error: RemoteRequestError) -> None:
    """The remote server can't answer, as RemoteServer.get_serialized_queries() on failure: previous list kept"""

    def fail(_display_format):
        remote_server.last_error = error
        return remote_server.serialized_queries

    monkeypatch.setattr(remote_server, "get_serialized_queries", fail)


@pytest.mark.unit
def test_load_remote_queries_builds_the_queries_the_remote_answers(
    mock_app_ctx, mock_user_ctx, remote_server, tmp_path, monkeypatch
):
    serialized = _serialized_queries(mock_app_ctx, mock_user_ctx, tmp_path, "BQUERY", "AQUERY")
    calls = _remote_answering(monkeypatch, remote_server, serialized)

    load = load_remote_queries(mock_app_ctx, mock_user_ctx, remote_server)

    assert calls == [mock_user_ctx.display_format]
    assert [q.name for q in load.queries] == ["AQUERY", "BQUERY"]
    assert all(q.remote_server is remote_server for q in load.queries)
    assert load.errors == []
    assert load.remote_server is remote_server
    assert load.remote_error is None
    assert load.remote_error_msg == ""


@pytest.mark.unit
def test_load_remote_queries_collects_the_queries_not_built(
    mock_app_ctx, mock_user_ctx, remote_server, tmp_path, monkeypatch
):
    serialized = _serialized_queries(mock_app_ctx, mock_user_ctx, tmp_path, "GOOD")
    _remote_answering(monkeypatch, remote_server, [*serialized, {"name": "BAD"}])

    load = load_remote_queries(mock_app_ctx, mock_user_ctx, remote_server)

    assert [q.name for q in load.queries] == ["GOOD"]
    assert len(load.errors) == 1
    assert load.remote_error is None


@pytest.mark.unit
def test_load_remote_queries_logs_the_queries_failing_to_build(
    mock_app_ctx, mock_user_ctx, remote_server, monkeypatch, caplog
):
    """Each error logged in English, the client translating it to show it: build_queries_from_remote() leaves the
    log to its caller"""
    _remote_answering(monkeypatch, remote_server, [{"name": "BAD"}])

    with caplog.at_level(logging.WARNING):
        load = load_remote_queries(mock_app_ctx, mock_user_ctx, remote_server)

    [error] = load.errors
    assert str(error).startswith(f"Error creating the remote query of '{remote_server.id_on_remote}': KeyError, ")
    assert [record.getMessage() for record in caplog.records] == [str(error)]


@pytest.mark.unit
def test_load_remote_queries_keeps_the_previous_queries_of_a_remote_unable_to_answer(
    mock_app_ctx, mock_user_ctx, remote_server, tmp_path, monkeypatch
):
    remote_server.serialized_queries = _serialized_queries(mock_app_ctx, mock_user_ctx, tmp_path, "PREVIOUS")
    error = RemoteRequestError("server unreachable")
    _remote_failing(monkeypatch, remote_server, error)

    load = load_remote_queries(mock_app_ctx, mock_user_ctx, remote_server)

    assert [q.name for q in load.queries] == ["PREVIOUS"]
    assert load.errors == []
    assert load.remote_error is error
    assert load.remote_error_msg == "The remote couldn't connect to Remote Server:\nserver unreachable"


@pytest.mark.unit
def test_remote_error_msg_names_the_server_by_its_id_without_description(
    mock_app_ctx, mock_user_ctx, remote_server, monkeypatch
):
    remote_server.description = ""
    _remote_failing(monkeypatch, remote_server, RemoteRequestError("server unreachable"))

    load = load_remote_queries(mock_app_ctx, mock_user_ctx, remote_server)

    assert load.remote_error_msg == "The remote couldn't connect to REMOTE_SRV:\nserver unreachable"


@pytest.mark.unit
def test_remote_error_msg_shows_the_error_of_the_remote_translated(
    mock_app_ctx, mock_user_ctx, remote_server, monkeypatch
):
    """The error keeps its English text for the logs: translated_msg() gives the one shown"""
    msgid = N_("The remote {remote} is unreachable: {error}")
    error = translatable_err(RemoteRequestError, msgid, remote="alice@srv:8000", error="timed out")
    _remote_failing(monkeypatch, remote_server, error)
    monkeypatch.setattr(i18n, "_", lambda text: f"<{text}>")

    load = load_remote_queries(mock_app_ctx, mock_user_ctx, remote_server)

    expected = "<The remote alice@srv:8000 is unreachable: timed out>"
    assert load.remote_error_msg == f"The remote couldn't connect to Remote Server:\n{expected}"


@pytest.mark.unit
def test_load_remote_queries_never_raises(mock_app_ctx, mock_user_ctx, remote_server, monkeypatch):
    """A caller waiting for it in another thread must always get an answer"""

    def boom(_display_format):
        raise RuntimeError("boom")

    monkeypatch.setattr(remote_server, "get_serialized_queries", boom)

    load = load_remote_queries(mock_app_ctx, mock_user_ctx, remote_server)

    assert load.queries == []
    [error] = load.errors
    assert isinstance(error, RuntimeError)
    assert str(error) == "boom"
    assert load.remote_server is remote_server
    assert load.remote_error is None
    assert load.remote_error_msg == ""
