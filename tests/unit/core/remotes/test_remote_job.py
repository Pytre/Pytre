"""
Tests for Pytre_Core/remote_job.py: executions by jobs, through RemoteServer.execute()
"""

import json
import threading
import time
from compression import zstd
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import cast

import httpx2
import pytest

from Pytre_Core import remote_job as remote_job_module
from Pytre_Core.remote_http import (
    REQUEST_TIMEOUT,
    RemoteAuthError,
    RemoteExecutionError,
    RemoteHTTPStatusError,
    RemoteInsecureChannelError,
    RemoteRequestError,
    RemoteStopped,
)
from Pytre_Core.remote_job import _JOB_READ_TIMEOUT, _JOB_RETRY_SECS, RemoteJob
from Pytre_Core.remote_protocol import JOB_ABANDON_SECS, JOB_MAX_DURATION, JOB_WAIT_SECS, Batch
from Pytre_Core.remotes import RemoteServer
from Pytre_Core.user_prefs import DisplayFormat
from tests.unit.core.remotes.fakes import (
    HTTPS_REQUIRED,
    FakeResponse,
)

# ================================================================================
# RemoteServer.execute - executions by jobs (/jobs)
# ================================================================================


class _FakeJobsServer:
    """Answers the requests of a RemoteJob through httpx2.MockTransport, from scripted answers per method and path:
    each answer is used once, the last one again for every following request. An answer is (status, body) - body a
    dict sent as JSON, bytes sent as is, or None - an httpx2.Response sent as is, or an exception raised instead of
    answering."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.answers: dict[tuple[str, str], list] = {
            ("POST", "/jobs"): [(201, {"job_id": "j1", "job_token": "jt1", "status": "running"})],
            ("GET", "/jobs/j1"): [(200, {"status": "ready"})],
            ("GET", "/jobs/j1/batches/1"): [(200, Batch(1, [], last=True, columns=[]).encode())],
            ("DELETE", "/jobs/j1"): [(204, None)],
        }

    def script(self, method: str, path: str, *answers) -> None:
        self.answers[(method, path)] = list(answers)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        answers = self.answers.get((request.method, request.url.path))
        if not answers:
            return httpx2.Response(404, json={"detail": "Unknown job"})

        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if callable(answer):
            answer = answer(request)
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, httpx2.Response):
            return answer

        status, body = cast(list, answer)
        if isinstance(body, bytes):
            return httpx2.Response(status, content=body, headers={"content-type": "application/json"})
        return httpx2.Response(status) if body is None else httpx2.Response(status, json=body)

    @property
    def calls(self) -> list[tuple[str, str]]:
        return [(request.method, request.url.path) for request in self.requests]


@pytest.fixture
def jobs_server(monkeypatch) -> _FakeJobsServer:
    """Every httpx2.Client created by RemoteJob talks to a _FakeJobsServer. /health answers ok."""
    server = _FakeJobsServer()
    real_client = httpx2.Client
    monkeypatch.setattr(
        httpx2, "Client", lambda **kwargs: real_client(transport=httpx2.MockTransport(server.handle), **kwargs)
    )
    _mock_health_check_ok(monkeypatch)
    return server


@pytest.fixture
def no_retry_wait(monkeypatch) -> list[float]:
    """RemoteJob doesn't wait between two tries: the delays it would have waited are recorded instead"""
    delays: list[float] = []
    monkeypatch.setattr(RemoteJob, "_wait_unless_stopped", lambda self, secs: delays.append(secs))
    return delays


def _mock_health_check_ok(monkeypatch) -> None:
    """Mocks the GET /health pre-flight check that execute() makes before creating the job"""
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse({"status": "ok"}))


def _batch(n: int, rows: list, last: bool, columns: list[str] | None = None) -> tuple[int, bytes]:
    return 200, Batch(n, rows, last, columns).encode()


def _run(remote_server: RemoteServer, should_stop=lambda: False) -> tuple[tuple, list[tuple]]:
    """Columns and rows of an execution"""
    with remote_server.execute("Q1", "hash1", DisplayFormat(), {"@p": "1"}, should_stop=should_stop) as cursor:
        return tuple(col[0] for col in cursor.description), list(cursor)


@pytest.mark.unit
def test_execute_creates_a_job_waits_for_it_then_reads_its_batches(remote_server, jobs_server):
    jobs_server.script("GET", "/jobs/j1", (200, {"status": "running"}), (200, {"status": "ready"}))
    jobs_server.script(
        "GET", "/jobs/j1/batches/1", _batch(1, [[1, "a"], [2, "b"]], last=False, columns=["id", "name"])
    )
    jobs_server.script("GET", "/jobs/j1/batches/2", _batch(2, [[3, "c"]], last=True))

    columns, rows = _run(remote_server)

    assert columns == ("id", "name")
    assert rows == [(1, "a"), (2, "b"), (3, "c")]
    assert jobs_server.calls == [
        ("POST", "/jobs"),
        ("GET", "/jobs/j1"),
        ("GET", "/jobs/j1"),
        ("GET", "/jobs/j1/batches/1"),
        ("GET", "/jobs/j1/batches/2"),
        ("DELETE", "/jobs/j1"),  # acknowledges the last batch
    ]


@pytest.mark.unit
def test_execute_sends_the_query_and_its_parameters_to_create_the_job(remote_server, jobs_server):
    _run(remote_server)

    creation = jobs_server.requests[0]
    assert str(creation.url) == "http://127.0.0.1:8000/jobs"
    assert json.loads(creation.content) == {
        "server_id": "SRV1",
        "query_id": "Q1",
        "template_hash": "hash1",
        "display_format": DisplayFormat().to_dict(),
        "display_parameters": {"@p": "1"},
    }


@pytest.mark.unit
def test_execute_decodes_wrapped_datetime_date_and_decimal(remote_server, jobs_server):
    values = [datetime(2026, 1, 2, 3, 4, 5), date(2026, 1, 2), Decimal("12.50")]
    jobs_server.script("GET", "/jobs/j1/batches/1", _batch(1, [values], last=True, columns=["dt", "d", "dec"]))

    _columns, rows = _run(remote_server)

    assert rows == [tuple(values)]


@pytest.mark.unit
def test_execute_announces_zstd_when_creating_the_job(remote_server, jobs_server):
    """The server compresses the batches only for a client announcing it: httpx2 does if it can decode zstd, which a
    Python, or a compiled client, without the compression.zstd module can't"""
    _run(remote_server)

    creation = jobs_server.requests[0]
    assert "zstd" in creation.headers["accept-encoding"]


@pytest.mark.unit
def test_execute_reads_batches_sent_in_zstd(remote_server, jobs_server):
    body = Batch(1, [(1, "a"), (2, "b")], last=True, columns=["id", "name"]).encode()
    headers = {"content-type": "application/json", "content-encoding": "zstd"}
    jobs_server.script("GET", "/jobs/j1/batches/1", httpx2.Response(200, content=zstd.compress(body), headers=headers))

    columns, rows = _run(remote_server)

    assert columns == ("id", "name")
    assert rows == [(1, "a"), (2, "b")]


@pytest.mark.unit
def test_execute_asks_again_for_a_batch_not_ready_yet(remote_server, jobs_server):
    jobs_server.script(
        "GET", "/jobs/j1/batches/1", (200, {"status": "pending"}), _batch(1, [[1]], last=True, columns=["id"])
    )

    _columns, rows = _run(remote_server)

    assert rows == [(1,)]
    assert jobs_server.calls.count(("GET", "/jobs/j1/batches/1")) == 2


@pytest.mark.unit
def test_execute_of_an_empty_result_has_its_columns_and_no_rows(remote_server, jobs_server):
    jobs_server.script("GET", "/jobs/j1/batches/1", _batch(1, [], last=True, columns=["id"]))

    assert _run(remote_server) == (("id",), [])


@pytest.mark.unit
@pytest.mark.parametrize("path", ["/jobs/j1", "/jobs/j1/batches/1"], ids=["execution", "batch"])
def test_execute_raises_remote_execution_error_on_an_error_status(remote_server, jobs_server, path):
    error = {"type": "AsyncSqlExecutionError", "message": "SQL error: Invalid object name"}
    jobs_server.script("GET", path, (200, {"status": "error", "error": error}))

    with pytest.raises(RemoteExecutionError, match="AsyncSqlExecutionError: SQL error: Invalid object name"):
        _run(remote_server)

    assert jobs_server.calls[-1] == ("DELETE", "/jobs/j1")


@pytest.mark.unit
@pytest.mark.parametrize("path", ["/jobs/j1", "/jobs/j1/batches/1"], ids=["execution", "batch"])
def test_execute_tells_the_message_of_a_job_cancelled_by_the_server(remote_server, jobs_server, path):
    """E.g. stopped by an admin: the user knows why"""
    error = {"type": "JobStopped", "message": "Stopped by an administrator"}
    jobs_server.script("GET", path, (200, {"status": "cancelled", "error": error}))

    with pytest.raises(RemoteExecutionError) as exc_info:
        _run(remote_server)

    assert str(exc_info.value) == f"Execution cancelled on {remote_server.remote.id}: Stopped by an administrator"
    assert jobs_server.calls[-1] == ("DELETE", "/jobs/j1")


@pytest.mark.unit
@pytest.mark.parametrize(
    "body", [{}, {"error": None}, {"error": {"type": "JobStopped"}}], ids=["none", "null", "no_message"]
)
def test_execute_tells_a_job_cancelled_by_the_server_without_a_message(remote_server, jobs_server, body):
    """E.g. at the server's shutdown, or a server not giving one"""
    jobs_server.script("GET", "/jobs/j1", (200, {"status": "cancelled"} | body))

    with pytest.raises(RemoteExecutionError) as exc_info:
        _run(remote_server)

    assert str(exc_info.value) == f"Execution cancelled on {remote_server.remote.id}"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("path", "status"), [("/jobs/j1", "ok"), ("/jobs/j1/batches/1", "running")], ids=["execution", "batch"]
)
def test_execute_tells_a_status_not_expected_at_this_point(remote_server, jobs_server, path, status):
    """E.g. a server of another version: never shown as a cancellation"""
    jobs_server.script("GET", path, (200, {"status": status}))

    with pytest.raises(RemoteExecutionError) as exc_info:
        _run(remote_server)

    assert str(exc_info.value) == f"Unexpected status {status} from {remote_server.remote.id}"
    assert jobs_server.calls[-1] == ("DELETE", "/jobs/j1")


@pytest.mark.unit
def test_execute_raises_remote_execution_error_for_a_job_lost_by_the_server(remote_server, jobs_server):
    jobs_server.script("GET", "/jobs/j1", (404, {"detail": "Unknown job"}))

    with pytest.raises(RemoteExecutionError, match="Execution lost"):
        _run(remote_server)


@pytest.mark.unit
def test_execute_raises_remote_execution_error_for_a_response_that_isnt_a_job_one(remote_server, jobs_server):
    jobs_server.script("GET", "/jobs/j1", (200, b"<html>proxy page</html>"))

    with pytest.raises(RemoteExecutionError, match="Unexpected response"):
        _run(remote_server)


@pytest.mark.unit
def test_execute_raises_remote_http_status_error_when_the_creation_is_refused(remote_server, jobs_server):
    jobs_server.script("POST", "/jobs", (409, {"detail": "Query is not up to date, refresh your query list"}))

    with pytest.raises(RemoteHTTPStatusError, match="Query is not up to date"):
        _run(remote_server)

    assert jobs_server.calls == [("POST", "/jobs")]  # no job to delete


@pytest.mark.unit
def test_execute_never_retries_the_creation_after_a_network_error(remote_server, jobs_server, no_retry_wait):
    """The job may have been created and only its response lost: a retry would execute the query twice"""
    jobs_server.script("POST", "/jobs", httpx2.ConnectError("boom"))

    with pytest.raises(RemoteRequestError):
        _run(remote_server)

    assert jobs_server.calls == [("POST", "/jobs")]
    assert no_retry_wait == []


@pytest.mark.unit
@pytest.mark.parametrize(
    "failure",
    [httpx2.ConnectError("boom"), (502, {"detail": "Bad gateway"}), (503, None), (504, None)],
    ids=["network", "502", "503", "504"],
)
def test_execute_retries_a_failed_request_with_a_growing_delay(remote_server, jobs_server, no_retry_wait, failure):
    jobs_server.script("GET", "/jobs/j1", failure, failure, (200, {"status": "ready"}))

    _run(remote_server)

    assert jobs_server.calls.count(("GET", "/jobs/j1")) == 3
    assert no_retry_wait == [1.0, 2.0]


@pytest.mark.unit
def test_execute_gives_up_once_the_retries_are_exhausted(remote_server, jobs_server, no_retry_wait, monkeypatch):
    monkeypatch.setattr(remote_job_module, "_JOB_RETRY_SECS", 0)
    jobs_server.script("GET", "/jobs/j1", httpx2.ConnectError("boom"))

    with pytest.raises(RemoteRequestError, match="lost during the execution"):
        _run(remote_server)

    assert jobs_server.calls[-1] == ("DELETE", "/jobs/j1")  # tried anyway, the server abandons the job otherwise


@pytest.mark.unit
def test_execute_creates_the_job_with_the_access_token_then_uses_the_job_token(remote_server, jobs_server):
    remote_server.address.access_token = "access-1"

    _run(remote_server)

    authorizations = [request.headers.get("Authorization") for request in jobs_server.requests]
    assert authorizations[0] == "Bearer access-1"
    assert set(authorizations[1:]) == {"Bearer jt1"}  # the status, the batch and the deletion


@pytest.mark.unit
def test_execute_ends_on_a_401_without_signing_in_again(remote_server, jobs_server, monkeypatch):
    """Its process can't sign in: only the UI's holds a refresh token, see Remote.ensure_session()"""
    jobs_server.script("GET", "/jobs/j1", (401, {"detail": "Invalid or expired job token"}))
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: pytest.fail("no sign-in from the execution process"))

    with pytest.raises(RemoteAuthError, match="sign in again"):
        _run(remote_server)

    assert jobs_server.calls.count(("GET", "/jobs/j1")) == 1
    assert jobs_server.calls[-1] == ("DELETE", "/jobs/j1")


@pytest.mark.unit
@pytest.mark.parametrize(
    "elapsed, error",
    [
        pytest.param(JOB_MAX_DURATION, RemoteExecutionError, id="after the maximum duration"),
        pytest.param(JOB_MAX_DURATION - timedelta(seconds=30), RemoteExecutionError, id="within the margin"),
        pytest.param(JOB_MAX_DURATION - timedelta(minutes=2), RemoteAuthError, id="before the margin"),
    ],
)
def test_execute_tells_a_401_at_the_end_of_the_job_token_from_an_ended_session(
    remote_server, jobs_server, monkeypatch, elapsed, error
):
    """The job's token lasts JOB_MAX_DURATION from its creation: a 401 near that end means the execution lasted too
    long, which signing in again wouldn't change"""
    clock = [1000.0]
    monkeypatch.setattr(remote_job_module, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=time.sleep))

    def expired_token(_request):
        clock[0] += elapsed.total_seconds()
        return 401, {"detail": "Invalid or expired job token"}

    jobs_server.script("GET", "/jobs/j1", expired_token)

    with pytest.raises(error) as raised:
        _run(remote_server)

    if error is RemoteExecutionError:
        hours = JOB_MAX_DURATION.total_seconds() / 3600
        assert f"lasted more than {hours:g} h" in str(raised.value)
    assert jobs_server.calls[-1] == ("DELETE", "/jobs/j1")


@pytest.mark.unit
def test_execute_stops_at_once_while_waiting_for_the_server(remote_server, jobs_server):
    """A status request can wait about 20 s on the server: a stop doesn't wait for it to end"""
    answering = threading.Event()
    release = threading.Event()

    def slow_status(_request):
        answering.set()
        release.wait(timeout=10)
        return 200, {"status": "running"}

    jobs_server.script("GET", "/jobs/j1", slow_status)
    started = time.monotonic()
    try:
        with pytest.raises(RemoteStopped):
            _run(remote_server, should_stop=answering.is_set)
    finally:
        release.set()

    assert time.monotonic() - started < 5
    assert jobs_server.calls[-1] == ("DELETE", "/jobs/j1")


@pytest.mark.unit
def test_execute_deletes_the_job_when_its_rows_are_left_unread(remote_server, jobs_server):
    jobs_server.script("GET", "/jobs/j1/batches/1", _batch(1, [[1], [2]], last=False, columns=["id"]))

    with remote_server.execute("Q1", "hash1", DisplayFormat(), {}) as cursor:
        next(iter(cursor))

    assert ("GET", "/jobs/j1/batches/2") not in jobs_server.calls
    assert jobs_server.calls[-1] == ("DELETE", "/jobs/j1")


@pytest.mark.unit
def test_the_job_is_deleted_with_a_short_timeout(remote_server, jobs_server):
    """The server answers it at once, and the process may be ending: not the long one of the waiting requests"""
    jobs_server.script("GET", "/jobs/j1/batches/1", _batch(1, [[1]], last=True, columns=["id"]))

    with remote_server.execute("Q1", "hash1", DisplayFormat(), {}) as cursor:
        list(cursor)

    timeouts = {(request.method, request.url.path): request.extensions["timeout"] for request in jobs_server.requests}
    assert timeouts[("DELETE", "/jobs/j1")]["read"] == REQUEST_TIMEOUT
    assert timeouts[("GET", "/jobs/j1/batches/1")]["read"] == _JOB_READ_TIMEOUT


@pytest.mark.unit
def test_execute_lets_errors_of_the_caller_through_unchanged(remote_server, jobs_server):
    with (
        pytest.raises(ValueError, match="caller failure"),
        remote_server.execute("Q1", "hash1", DisplayFormat(), {}),
    ):
        raise ValueError("caller failure")

    assert jobs_server.calls[-1] == ("DELETE", "/jobs/j1")


@pytest.mark.unit
def test_execute_ends_normally_even_if_the_job_can_not_be_deleted(remote_server, jobs_server):
    jobs_server.script("DELETE", "/jobs/j1", httpx2.ConnectError("boom"))

    assert _run(remote_server) == ((), [])


@pytest.mark.unit
def test_execute_checks_health_before_creating_the_job(remote_server, jobs_server, monkeypatch):
    captured = {}

    def fake_get(url, timeout=None):
        captured["url"] = url
        return FakeResponse({"status": "ok"})

    monkeypatch.setattr(httpx2, "get", fake_get)

    _run(remote_server)

    assert captured["url"] == "http://127.0.0.1:8000/health"


@pytest.mark.unit
def test_execute_fails_fast_without_creating_a_job_if_health_check_fails(remote_server, jobs_server, monkeypatch):
    """If Pytre_Server itself is unreachable, execute() fails on the short /health timeout. Delegated to
    Remote.check_health() - see its own tests for the exception-wrapping details."""

    def fake_get(**kwargs):
        raise httpx2.ConnectError("boom")

    monkeypatch.setattr(httpx2, "get", fake_get)

    with pytest.raises(RemoteRequestError):
        _run(remote_server)

    assert jobs_server.calls == []


@pytest.mark.unit
def test_the_client_delays_fit_the_jobs_contract():
    """A response comes before the read timeout, and a request retried until the end of the client's retry window
    still finds the job: the server keeps it JOB_ABANDON_SECS without news"""
    assert _JOB_READ_TIMEOUT > JOB_WAIT_SECS
    assert _JOB_RETRY_SECS + JOB_WAIT_SECS < JOB_ABANDON_SECS


@pytest.mark.unit
def test_remote_job_waits_unless_stopped(remote_server):
    job = RemoteJob(remote_server.remote, should_stop=lambda: True)
    try:
        with pytest.raises(RemoteStopped):
            job._wait_unless_stopped(10)
    finally:
        job.__exit__(None, None, None)


# ================================================================================
# Plain HTTP refused by the remote
# ================================================================================


@pytest.mark.unit
def test_execute_tells_a_job_refused_over_plain_http(remote_server, jobs_server):
    jobs_server.script("POST", "/jobs", (403, HTTPS_REQUIRED))

    with pytest.raises(RemoteInsecureChannelError, match="requires HTTPS"):
        _run(remote_server)
