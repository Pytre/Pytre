"""
Integration tests for the /jobs routes (Pytre_Server/routes/client_jobs.py): a job is created once its request is
checked (Pytre_Server/routes/client_execution.py), then its status and batches are asked for. The SQL driver is
faked except in the test marked `requires_docker`, which reads a real result.

The TestClient is used as a context manager: its event loop then lives for the whole test, as the server's does,
so a job created by a request goes on running between two requests.
"""

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from fastapi.testclient import TestClient

import Pytre_Core.kee as kee_module
from Pytre_Core.sql_query.query_drivers_server import AsyncSqlConnectionError, PyMssqlDriver
from Pytre_Server import app as app_module, jobs as jobs_module
from Pytre_Server.app import create_app
from Pytre_Server.jobs import ENDED_KEEP_SECS, JobRegistry
from Pytre_Server.query_catalog import QueryCatalog
from Pytre_Server.sessions import RevokeReason
from tests.integration.conftest import (
    TEST_BASE_URL,
    TEST_DB_PASSWORD,
    TEST_DB_PATH,
    TEST_DISPLAY_FORMAT,
    TEST_QUERY_ID,
    TEST_SERVER_ID,
    TEST_USERNAME,
    requires_docker,
)
from tests.resources.build_test_keepass import TEST_USER_PASSWORD

pytestmark = pytest.mark.integration

BATCH_SIZE = 1  # every result is read in several batches, a single row one too: its last batch is empty


@pytest.fixture
def jobs_client(monkeypatch):
    monkeypatch.setattr(kee_module, "KEE_FILE", TEST_DB_PATH)
    monkeypatch.setattr(jobs_module, "JOB_WAIT_SECS", 0.2)
    with TestClient(create_app(master_key=TEST_DB_PASSWORD, batch_size=BATCH_SIZE), base_url=TEST_BASE_URL) as client:
        yield client


@pytest.fixture
def headers(jobs_client) -> dict[str, str]:
    response = jobs_client.post("/login", json={"username": TEST_USERNAME, "password": TEST_USER_PASSWORD})
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


class _FakeResult:
    def __init__(self, rows: list[tuple]):
        self._rows = rows
        self.closed = False

    def columns(self) -> list[str]:
        return ["id", "label"]

    async def fetch(self, n: int) -> list[tuple]:
        batch, self._rows = self._rows[:n], self._rows[n:]
        return batch

    async def close(self) -> None:
        self.closed = True


class _FakeExecution:
    """What every execution on the mssql test server gives: `rows`, after `delay` seconds. Keeps the SQL parameters
    of the last execution."""

    def __init__(self) -> None:
        self.rows: list[tuple] = [(1, "a"), (2, "b"), (3, "c")]
        self.delay: float = 0
        self.params: dict | None = None


@pytest.fixture
def fake_execution(monkeypatch) -> _FakeExecution:
    execution = _FakeExecution()

    async def fake_execute(_driver, _template, params):
        execution.params = params
        await asyncio.sleep(execution.delay)
        return _FakeResult(list(execution.rows))

    monkeypatch.setattr(PyMssqlDriver, "execute", fake_execute)
    return execution


def _request_body(client: TestClient, headers: dict, **changes) -> dict:
    params = {"server_id": TEST_SERVER_ID, "display_format": json.dumps(TEST_DISPLAY_FORMAT)}
    queries = {q["name"]: q for q in client.get("/queries", params=params, headers=headers).json()}
    template = queries[TEST_QUERY_ID]["cmd_template"]

    body = {
        "server_id": TEST_SERVER_ID,
        "query_id": TEST_QUERY_ID,
        "template_hash": hashlib.sha256(template.encode("utf-8")).hexdigest(),
        "display_format": TEST_DISPLAY_FORMAT,
        "display_parameters": {"@1": ""},
    }
    return body | changes


def _job_headers(creation: httpx2.Response) -> dict[str, str]:
    """Headers of the other routes of the job created by `creation`: its own token, see require_job_token()"""
    return {"Authorization": f"Bearer {creation.json()['job_token']}"}


def _create(client: TestClient, headers: dict) -> tuple[str, dict[str, str]]:
    """Creates a job with the access token of `headers`. Returns its id and the headers of its other routes."""
    response = client.post("/jobs", json=_request_body(client, headers), headers=headers)
    assert response.status_code == 201
    return response.json()["job_id"], _job_headers(response)


def _wait_ready(client: TestClient, headers: dict, job_id: str) -> dict:
    for _ in range(50):
        body = client.get(f"/jobs/{job_id}", headers=headers).json()
        if body["status"] != "running":
            return body
    pytest.fail("the job never ended")


def _read_all(client: TestClient, headers: dict, job_id: str) -> tuple[list, list]:
    columns, rows, n = [], [], 1
    while True:
        body = client.get(f"/jobs/{job_id}/batches/{n}", headers=headers).json()
        if body["status"] == "pending":
            continue
        assert body["status"] == "ok", body
        columns = body.get("columns", columns)
        rows += body["rows"]
        if body["last"]:
            return columns, rows
        n += 1


def _slots_all_free(client: TestClient) -> bool:
    state = client.app.state.server  # type: ignore  # the app built by create_app()
    semaphore = state.resources.user_semaphores[TEST_USERNAME]
    for _ in range(50):
        if semaphore._value == state.max_concurrency_per_user:
            return True
        time.sleep(0.02)  # closed in the background
    return False


# ------------------------------------------------------------------------------
# A job from its creation to its last batch
# ------------------------------------------------------------------------------


def test_a_job_runs_then_its_result_is_read_by_batches(jobs_client, headers, fake_execution):
    response = jobs_client.post("/jobs", json=_request_body(jobs_client, headers), headers=headers)

    assert response.status_code == 201
    assert response.json()["status"] == "running"
    job_id, job_headers = response.json()["job_id"], _job_headers(response)

    assert _wait_ready(jobs_client, job_headers, job_id) == {"status": "ready"}
    columns, rows = _read_all(jobs_client, job_headers, job_id)

    assert columns == ["id", "label"]
    assert rows == [list(row) for row in fake_execution.rows]
    assert jobs_client.delete(f"/jobs/{job_id}", headers=job_headers).status_code == 204
    assert jobs_client.get(f"/jobs/{job_id}", headers=job_headers).status_code == 404
    assert _slots_all_free(jobs_client)


def test_a_job_still_executing_is_running(jobs_client, headers, fake_execution):
    fake_execution.delay = 5
    job_id, job_headers = _create(jobs_client, headers)

    assert jobs_client.get(f"/jobs/{job_id}", headers=job_headers).json() == {"status": "running"}

    jobs_client.delete(f"/jobs/{job_id}", headers=job_headers)


def test_a_job_stopped_while_executing_frees_the_users_slot(jobs_client, headers, fake_execution):
    fake_execution.delay = 5
    job_id, job_headers = _create(jobs_client, headers)

    assert jobs_client.delete(f"/jobs/{job_id}", headers=job_headers).status_code == 204
    assert _slots_all_free(jobs_client)


def test_the_start_of_a_job_is_logged_with_its_short_id(jobs_client, headers, fake_execution, caplog):
    with caplog.at_level(logging.INFO):
        job_id, _job_headers = _create(jobs_client, headers)

    started = f"Job {job_id[:8]} started for '{TEST_USERNAME}': '{TEST_QUERY_ID}' on '{TEST_SERVER_ID}'"
    assert started in [r.getMessage() for r in caplog.records]


def test_a_job_knows_the_address_of_its_client(jobs_client, headers, fake_execution):
    job_id, _job_headers = _create(jobs_client, headers)

    job = jobs_client.app.state.server.resources.jobs.get(job_id, TEST_USERNAME)

    assert job.client_ip == "testclient"  # the TestClient's


def test_a_job_failing_to_connect_reports_the_server_unavailable(jobs_client, headers, monkeypatch):
    async def _raise_unreachable(self):
        raise AsyncSqlConnectionError("Failed to connect: connection refused.")

    monkeypatch.setattr(PyMssqlDriver, "connect", _raise_unreachable)
    job_id, job_headers = _create(jobs_client, headers)

    body = _wait_ready(jobs_client, job_headers, job_id)

    assert body["status"] == "error"
    assert body["error"] == {
        "type": "AsyncSqlConnectionError",
        "message": "Server unavailable: Failed to connect: connection refused.",
    }
    assert _slots_all_free(jobs_client)


def test_a_batch_before_the_end_of_the_execution_is_refused(jobs_client, headers, fake_execution):
    fake_execution.delay = 5
    job_id, job_headers = _create(jobs_client, headers)

    assert jobs_client.get(f"/jobs/{job_id}/batches/1", headers=job_headers).status_code == 409

    jobs_client.delete(f"/jobs/{job_id}", headers=job_headers)


def test_a_batch_out_of_sequence_is_refused(jobs_client, headers, fake_execution):
    job_id, job_headers = _create(jobs_client, headers)
    _wait_ready(jobs_client, job_headers, job_id)

    assert jobs_client.get(f"/jobs/{job_id}/batches/2", headers=job_headers).status_code == 409


def test_a_batch_number_below_1_is_invalid(jobs_client, headers, fake_execution):
    job_id, job_headers = _create(jobs_client, headers)

    assert jobs_client.get(f"/jobs/{job_id}/batches/0", headers=job_headers).status_code == 422


# ------------------------------------------------------------------------------
# Refused requests
# ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "method, path", [("post", "/jobs"), ("get", "/jobs/x"), ("get", "/jobs/x/batches/1"), ("delete", "/jobs/x")]
)
def test_jobs_require_an_access_token(jobs_client, method, path):
    assert getattr(jobs_client, method)(path).status_code == 401


@pytest.mark.parametrize(
    "method, path", [("get", "/jobs/other"), ("get", "/jobs/other/batches/1"), ("delete", "/jobs/other")]
)
def test_the_token_of_a_job_is_refused_for_another_job(jobs_client, headers, fake_execution, method, path):
    job_id, job_headers = _create(jobs_client, headers)

    assert getattr(jobs_client, method)(path, headers=job_headers).status_code == 401

    jobs_client.delete(f"/jobs/{job_id}", headers=job_headers)


@pytest.mark.parametrize("method, suffix", [("get", ""), ("get", "/batches/1"), ("delete", "")])
def test_the_routes_of_a_job_refuse_an_access_token(jobs_client, headers, fake_execution, method, suffix):
    """Only the job's token: an access token stolen from the client doesn't read the batches of its jobs"""
    job_id, job_headers = _create(jobs_client, headers)

    assert getattr(jobs_client, method)(f"/jobs/{job_id}{suffix}", headers=headers).status_code == 401

    jobs_client.delete(f"/jobs/{job_id}", headers=job_headers)


def test_the_token_of_a_job_is_refused_once_its_session_is_revoked(jobs_client, headers, fake_execution):
    job_id, job_headers = _create(jobs_client, headers)
    sessions = jobs_client.app.state.server.resources.sessions
    [session] = jobs_client.portal.call(sessions.user_active_sessions, TEST_USERNAME)
    jobs_client.portal.call(sessions.revoke_session, session.sid, RevokeReason.ADMIN)

    assert jobs_client.get(f"/jobs/{job_id}", headers=job_headers).status_code == 401


def _stop_logs(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "stopped by" in r.getMessage()]


def test_a_stop_while_executing_is_logged(jobs_client, headers, fake_execution, caplog):
    fake_execution.delay = 5
    job_id, job_headers = _create(jobs_client, headers)

    with caplog.at_level(logging.INFO):
        jobs_client.delete(f"/jobs/{job_id}", headers=job_headers)

    assert _stop_logs(caplog) == [f"Job {job_id[:8]} stopped by '{TEST_USERNAME}' while executing"]


@pytest.mark.parametrize(
    "batches_read, told",
    [(0, "before its first batch"), (2, "after batch 2")],
    ids=["before_the_first_batch", "after_batch_2"],
)
def test_a_stop_while_reading_the_result_is_logged_with_the_batches_sent(
    jobs_client, headers, fake_execution, caplog, batches_read, told
):
    """Otherwise the server would tell nothing: the stop would look like the end of a full reading"""
    job_id, job_headers = _create(jobs_client, headers)
    _wait_ready(jobs_client, job_headers, job_id)
    for n in range(1, batches_read + 1):
        assert jobs_client.get(f"/jobs/{job_id}/batches/{n}", headers=job_headers).json()["status"] == "ok"

    with caplog.at_level(logging.INFO):
        jobs_client.delete(f"/jobs/{job_id}", headers=job_headers)

    assert _stop_logs(caplog) == [f"Job {job_id[:8]} stopped by '{TEST_USERNAME}' while reading its result, {told}"]


def test_the_acknowledgment_of_a_full_reading_is_not_a_stop(jobs_client, headers, fake_execution, caplog):
    job_id, job_headers = _create(jobs_client, headers)
    _wait_ready(jobs_client, job_headers, job_id)
    _read_all(jobs_client, job_headers, job_id)

    with caplog.at_level(logging.INFO):
        assert jobs_client.delete(f"/jobs/{job_id}", headers=job_headers).status_code == 204

    assert _stop_logs(caplog) == []


def test_a_deleted_job_is_not_found(jobs_client, headers, fake_execution):
    job_id, job_headers = _create(jobs_client, headers)
    jobs_client.delete(f"/jobs/{job_id}", headers=job_headers)

    assert jobs_client.get(f"/jobs/{job_id}", headers=job_headers).status_code == 404
    assert jobs_client.delete(f"/jobs/{job_id}", headers=job_headers).status_code == 404


def test_a_job_of_another_user_is_not_found(jobs_client, headers, fake_execution):
    job_id, job_headers = _create(jobs_client, headers)
    jobs_client.app.state.server.resources.jobs.get(job_id, TEST_USERNAME).username = "someone_else"

    assert jobs_client.get(f"/jobs/{job_id}", headers=job_headers).status_code == 404
    assert jobs_client.delete(f"/jobs/{job_id}", headers=job_headers).status_code == 404


# ------------------------------------------------------------------------------
# A job stopped by an admin
# ------------------------------------------------------------------------------

STOPPED = {"status": "cancelled", "error": {"type": "JobStopped", "message": "Stopped by an administrator"}}


def _in_server_loop[T](client: TestClient, call: Callable[[JobRegistry], T]) -> T:
    """`call` on the job registry, in the event loop of the server: e.g. a removed job is closed there"""
    jobs: JobRegistry = client.app.state.server.resources.jobs  # type: ignore  # the app built by create_app()
    assert client.portal is not None  # the TestClient used as a context manager
    return client.portal.call(call, jobs)


def _stop_by_an_admin(client: TestClient, job_id: str) -> None:
    _in_server_loop(client, lambda jobs: jobs.stop(job_id))


def _wait_listed_as_ended(client: TestClient) -> None:
    for _ in range(50):
        if _in_server_loop(client, JobRegistry.ended):
            return
        time.sleep(0.02)  # closed in the background
    pytest.fail("the job was never listed as ended")


@pytest.mark.parametrize("suffix", ["", "/batches/1"], ids=["status", "batch"])
def test_a_job_stopped_by_an_admin_tells_its_client(jobs_client, headers, fake_execution, suffix):
    fake_execution.delay = 5
    job_id, job_headers = _create(jobs_client, headers)

    _stop_by_an_admin(jobs_client, job_id)

    response = jobs_client.get(f"/jobs/{job_id}{suffix}", headers=job_headers)
    assert (response.status_code, response.json()) == (200, STOPPED)
    assert _slots_all_free(jobs_client)


def test_a_job_stopped_by_an_admin_still_tells_its_client_once_closed(jobs_client, headers, fake_execution):
    fake_execution.delay = 5
    job_id, job_headers = _create(jobs_client, headers)
    _stop_by_an_admin(jobs_client, job_id)

    _wait_listed_as_ended(jobs_client)

    assert jobs_client.get(f"/jobs/{job_id}", headers=job_headers).json() == STOPPED


def test_deleting_a_job_stopped_by_an_admin_acknowledges_its_stop(jobs_client, headers, fake_execution, caplog):
    fake_execution.delay = 5
    job_id, job_headers = _create(jobs_client, headers)
    _stop_by_an_admin(jobs_client, job_id)

    with caplog.at_level(logging.INFO):
        assert jobs_client.delete(f"/jobs/{job_id}", headers=job_headers).status_code == 204

    assert _stop_logs(caplog) == []


def test_a_job_stopped_by_an_admin_is_not_found_once_forgotten(jobs_client, headers, fake_execution):
    fake_execution.delay = 5
    job_id, job_headers = _create(jobs_client, headers)
    _stop_by_an_admin(jobs_client, job_id)
    _wait_listed_as_ended(jobs_client)

    later = datetime.now(UTC) + timedelta(seconds=ENDED_KEEP_SECS + 1)
    _in_server_loop(jobs_client, lambda jobs: jobs.prune_ended(later))

    assert jobs_client.get(f"/jobs/{job_id}", headers=job_headers).status_code == 404


@pytest.mark.parametrize(
    "changes, expected",
    [
        ({"query_id": "UNKNOWN_QUERY"}, 404),
        ({"server_id": "UNKNOWN_SERVER"}, 404),
        ({"template_hash": "stale_hash_value"}, 409),
        ({"display_parameters": {"@unknown": "x"}}, 409),
        ({"display_parameters": {"@1": "not-a-date"}}, 400),
    ],
    ids=["unknown_query", "unknown_server", "stale_hash", "parameters_mismatch", "invalid_value"],
)
def test_a_job_is_refused_for_an_invalid_request(jobs_client, headers, changes, expected):
    body = _request_body(jobs_client, headers, **changes)

    assert jobs_client.post("/jobs", json=body, headers=headers).status_code == expected
    assert len(jobs_client.app.state.server.resources.jobs) == 0


def test_a_job_is_refused_for_a_query_failing_to_build_logged_with_its_user(jobs_client, headers, tmp_path, caplog):
    """As an unknown query for its client: the reason is only for the admin, in the log"""
    body = _request_body(jobs_client, headers)
    broken = "/*\ncode: BAD\n*/\nDECLARE\n@!X as int = 1  -- Desc|ENTRY\n;\nSELECT 1"
    (tmp_path / f"{body['query_id']}.sql").write_text(broken)
    jobs_client.app.state.server = replace(jobs_client.app.state.server, query_catalog=QueryCatalog.load(tmp_path))

    with caplog.at_level(logging.WARNING):
        response = jobs_client.post("/jobs", json=body, headers=headers)

    assert response.status_code == 404
    [message] = [record.getMessage() for record in caplog.records if "failed to build" in record.getMessage()]
    assert message.startswith(f"Query '{body['query_id']}.sql' failed to build for '{TEST_USERNAME}': ValueError, ")


def test_a_job_is_refused_when_the_user_is_at_the_concurrency_limit(jobs_client, headers):
    body = _request_body(jobs_client, headers)
    jobs_client.app.state.server.resources.user_semaphores[TEST_USERNAME] = asyncio.Semaphore(0)  # already exhausted

    assert jobs_client.post("/jobs", json=body, headers=headers).status_code == 429


@pytest.mark.parametrize("display_format", [None, {"date_format": "%d/%m", "decimal_separator": ","}])
def test_a_job_is_refused_for_a_missing_or_invalid_display_format(jobs_client, headers, display_format):
    body = _request_body(jobs_client, headers)
    if display_format is None:
        del body["display_format"]
    else:
        body["display_format"] = display_format

    assert jobs_client.post("/jobs", json=body, headers=headers).status_code == 422


@pytest.mark.parametrize(
    "date_format, display_value", [("%d/%m/%Y", "10/03/2025"), ("%m/%d/%Y", "03/10/2025"), ("%Y-%m-%d", "2025-03-10")]
)
def test_a_job_reads_the_parameters_with_the_client_display_format(
    jobs_client, headers, fake_execution, date_format, display_value
):
    """The same date typed in different formats reaches the database as the same value"""
    display_format = {"date_format": date_format, "decimal_separator": ","}
    body = _request_body(jobs_client, headers, display_format=display_format, display_parameters={"@1": display_value})

    creation = jobs_client.post("/jobs", json=body, headers=headers)
    _wait_ready(jobs_client, _job_headers(creation), creation.json()["job_id"])

    assert fake_execution.params == {"@1": "2025-03-10"}


def test_a_job_builds_only_the_requested_query(jobs_client, headers, fake_execution, monkeypatch):
    """Building every query of the catalog would re-log the errors of every unrelated broken one, on each job"""
    from Pytre_Server.routes import client_execution

    original = client_execution.build_queries_from_parsers
    parser_counts = []

    def spy(app_ctx, user_ctx, parsers):
        parser_counts.append(len(parsers))
        return original(app_ctx, user_ctx, parsers)

    monkeypatch.setattr(client_execution, "build_queries_from_parsers", spy)

    jobs_client.post("/jobs", json=_request_body(jobs_client, headers), headers=headers)

    assert parser_counts == [1]


def _exempt_from_the_hash_check(client: TestClient, days: int) -> None:
    until = datetime.now(UTC) + timedelta(days=days)
    client.app.state.server.resources.ignore_hash_until[TEST_QUERY_ID] = until  # type: ignore  # create_app()'s


def test_a_job_with_a_stale_hash_is_accepted_while_its_query_is_exempted(jobs_client, headers, fake_execution):
    _exempt_from_the_hash_check(jobs_client, days=1)
    body = _request_body(jobs_client, headers, template_hash="stale_hash_value")

    assert jobs_client.post("/jobs", json=body, headers=headers).status_code == 201


def test_a_job_still_checks_the_parameters_while_its_query_is_exempted(jobs_client, headers):
    """The exemption only covers the SQL body: the template hash never covers the parameters"""
    _exempt_from_the_hash_check(jobs_client, days=1)
    body = _request_body(jobs_client, headers, template_hash="stale_hash_value", display_parameters={"@unknown": "x"})

    assert jobs_client.post("/jobs", json=body, headers=headers).status_code == 409


def test_a_job_with_a_stale_hash_is_refused_once_the_exemption_expired(jobs_client, headers):
    _exempt_from_the_hash_check(jobs_client, days=-1)
    body = _request_body(jobs_client, headers, template_hash="stale_hash_value")

    assert jobs_client.post("/jobs", json=body, headers=headers).status_code == 409


# ------------------------------------------------------------------------------
# Compression of the batches
# ------------------------------------------------------------------------------


def _first_batch(client: TestClient, headers: dict, creation_headers: dict) -> httpx2.Response:
    """Response carrying the first batch of a job created with `creation_headers` added"""
    response = client.post("/jobs", json=_request_body(client, headers), headers=headers | creation_headers)
    assert response.headers.get("content-encoding") is None  # the creation answer is never compressed
    job_id, job_headers = response.json()["job_id"], _job_headers(response)

    status = client.get(f"/jobs/{job_id}", headers=job_headers)
    assert status.headers.get("content-encoding") is None
    assert status.json() == {"status": "ready"}

    return client.get(f"/jobs/{job_id}/batches/1", headers=job_headers)


def test_the_batches_are_sent_in_zstd_to_a_client_announcing_it(jobs_client, headers, fake_execution):
    """httpx2 announces zstd, as the TestClient does, and decompresses it on its own"""
    assert "zstd" in jobs_client.headers["accept-encoding"]

    response = _first_batch(jobs_client, headers, {})

    assert response.headers["content-encoding"] == "zstd"
    assert int(response.headers["content-length"]) == response.num_bytes_downloaded
    assert response.json()["rows"] == [list(fake_execution.rows[0])]


def test_the_batches_are_sent_as_json_to_a_client_not_announcing_zstd(jobs_client, headers, fake_execution):
    """The choice is made at the creation of the job: the batch requests announcing zstd don't change it"""
    response = _first_batch(jobs_client, headers, {"Accept-Encoding": "gzip, deflate"})

    assert response.headers.get("content-encoding") is None
    assert response.json()["rows"] == [list(fake_execution.rows[0])]


def test_the_batches_are_sent_as_json_by_a_server_without_zstd(jobs_client, headers, fake_execution, monkeypatch):
    monkeypatch.setattr(jobs_module, "zstd", None)

    response = _first_batch(jobs_client, headers, {})

    assert response.headers.get("content-encoding") is None
    assert response.json()["rows"] == [list(fake_execution.rows[0])]


@pytest.mark.parametrize("available", [True, False])
def test_the_start_warns_only_a_server_without_zstd(monkeypatch, caplog, available):
    monkeypatch.setattr(kee_module, "KEE_FILE", TEST_DB_PATH)
    monkeypatch.setattr(app_module, "ZSTD_AVAILABLE", available)

    with caplog.at_level(logging.WARNING):
        create_app(master_key=TEST_DB_PASSWORD)

    warnings = [r for r in caplog.records if "zstd" in r.message and r.levelno == logging.WARNING]
    assert len(warnings) == (0 if available else 1)


# ------------------------------------------------------------------------------
# Real execution
# ------------------------------------------------------------------------------


@requires_docker
def test_a_job_reads_a_real_result(jobs_client, headers):
    job_id, job_headers = _create(jobs_client, headers)

    assert _wait_ready(jobs_client, job_headers, job_id) == {"status": "ready"}
    columns, rows = _read_all(jobs_client, job_headers, job_id)
    jobs_client.delete(f"/jobs/{job_id}", headers=job_headers)

    assert columns == ["id", "label", "filter_date"]
    assert rows and all(len(row) == len(columns) for row in rows)
