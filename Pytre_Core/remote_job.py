"""
Execution of a query on a remote, seen from the client: its job created, waited for and read by batches through short
requests, and the cursor over its rows.
"""

import logging
import time
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Self

import httpx2

from Pytre_Core.i18n import N_, translatable_err
from Pytre_Core.remote_http import (
    REQUEST_TIMEOUT,
    RemoteAuthError,
    RemoteError,
    RemoteExecutionError,
    RemoteHTTPStatusError,
    RemoteRequestError,
    RemoteStopped,
    detail_from_response,
    https_required_error,
)
from Pytre_Core.remote_protocol import JOB_ABANDON_SECS, JOB_MAX_DURATION, JOB_WAIT_SECS, Batch, JobKey, JobStatus
from Pytre_Core.system_errors import connection_error
from Pytre_Core.utils import log as _log

if TYPE_CHECKING:
    from Pytre_Core.remotes import Remote  # only for the annotations: remotes imports this module


_JOB_READ_TIMEOUT = 3 * JOB_WAIT_SECS  # seconds - a /jobs response comes within JOB_WAIT_SECS, plus a margin
_JOB_RETRY_SECS = JOB_ABANDON_SECS - 30  # seconds - retried while the server keeps the job, 30 s to spare
_JOB_RETRIED_STATUSES = {
    httpx2.codes.BAD_GATEWAY,
    httpx2.codes.SERVICE_UNAVAILABLE,
    httpx2.codes.GATEWAY_TIMEOUT,
}  # a proxy or the server briefly unavailable
_JOB_DURATION_MARGIN = timedelta(minutes=1)  # a 401 this close to JOB_MAX_DURATION comes from the job's token end
_STOP_CHECK_SECS = 0.2  # how often a stop is looked for while waiting for the server


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


class RemoteJob:
    """A job of a remote seen from the client, through short requests only. A request that can be stopped is sent
    from a worker thread, so the caller stops waiting as soon as `should_stop` says so. On exit, as a context
    manager: the job is deleted on the server and the HTTP connection closed."""

    def __init__(self, remote: Remote, should_stop: Callable[[], bool]) -> None:
        self.id: str | None = None
        self._job_token: str = ""  # given by POST /jobs: the only token its other routes accept
        self._started: float = 0.0  # monotonic time just before POST /jobs: its token can't end sooner
        self._remote: Remote = remote
        self._should_stop: Callable[[], bool] = should_stop

        self._http_client = httpx2.Client(timeout=httpx2.Timeout(REQUEST_TIMEOUT, read=_JOB_READ_TIMEOUT))
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="remote_job")

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc_info: object) -> None:
        try:
            self._delete()
        finally:
            self._worker.shutdown(wait=False, cancel_futures=True)  # a request still waiting is dropped
            self._http_client.close()

    # ------------------------------------------------------------------------------------------
    # steps of an execution
    # ------------------------------------------------------------------------------------------
    def start(self, query_data: dict[str, Any]) -> None:
        """Creates the job, then waits for the end of its execution, each status request waiting at most
        JOB_WAIT_SECS on the server. The creation is never retried automatically: if the job was created but its
        response lost, a retry would execute the query twice. The error is reported, and the user decides whether
        to run it again."""

        self._started = time.monotonic()
        response = self._request("POST", "/jobs", query_data, retry=False, stoppable=False)

        job_data = self._read_data(response)
        self.id = str(job_data[JobKey.JOB_ID])
        self._job_token = str(job_data[JobKey.JOB_TOKEN])

        while True:
            job_data = self._read_data(self._request("GET", f"/jobs/{self.id}"))

            if job_data[JobKey.STATUS] == JobStatus.READY:
                return

            if job_data[JobKey.STATUS] != JobStatus.RUNNING:
                raise self._status_error(job_data)

    def cursor(self) -> RemoteCursor:
        """Cursor over the result: the first batch is asked for at once, for its columns, the next ones as the rows
        are read"""
        first = self._get_batch(1)
        return RemoteCursor(tuple(first.columns or ()), self._rows_from(first))

    def _rows_from(self, batch: Batch) -> Generator[tuple]:
        """Rows of `batch` then of the next batches, each one asked for once the previous one is read"""
        while True:
            yield from batch.rows

            if batch.last:
                return

            batch = self._get_batch(batch.n + 1)

    def _get_batch(self, n: int) -> Batch:
        """Batch `n`, asked for again while the server answers it isn't ready yet"""
        while True:
            job_data = self._read_data(self._request("GET", f"/jobs/{self.id}/batches/{n}"))

            if job_data[JobKey.STATUS] == JobStatus.PENDING:
                continue

            if job_data[JobKey.STATUS] != JobStatus.OK:
                raise self._status_error(job_data)

            try:
                return Batch.decode(job_data)
            except (KeyError, TypeError, ValueError) as e:
                msg = N_("Unexpected batch {n} from {remote}")
                raise translatable_err(RemoteExecutionError, msg, n=n, remote=self._remote.id) from e

    def _delete(self) -> None:
        """Stops the job, or acknowledges its last batch, with a short timeout: the server answers at once, and the
        process may be ending. Never raises: the server abandons it anyway"""
        if self.id is None:
            return

        try:
            response = self._request(
                "DELETE", f"/jobs/{self.id}", retry=False, stoppable=False, timeout=REQUEST_TIMEOUT
            )
            if response.status_code not in (httpx2.codes.NO_CONTENT, httpx2.codes.NOT_FOUND):
                log(f"Job {self.id} not deleted on {self._remote.id}: HTTP {response.status_code}", logging.DEBUG)
        except RemoteError as e:
            log(f"Job {self.id} not deleted on {self._remote.id}: {e}", logging.DEBUG)

    # ------------------------------------------------------------------------------------------
    # requests: authentication, retries and stop
    # ------------------------------------------------------------------------------------------
    @property
    def _auth_headers(self) -> dict[str, str]:
        """The job's token once created otherwise the remote's access token to create it"""
        if self._job_token:
            return {"Authorization": f"Bearer {self._job_token}"}
        return self._remote.auth_headers

    def _job_token_expired(self) -> bool:
        """Whether the job's token has reached the end of its lifetime, or is about to"""
        if not self._job_token:
            return False
        elapsed = time.monotonic() - self._started
        return elapsed >= (JOB_MAX_DURATION - _JOB_DURATION_MARGIN).total_seconds()

    def _request(
        self,
        method: str,
        route: str,
        body: dict | None = None,
        retry: bool = True,
        stoppable: bool = True,
        timeout: float | None = None,
    ) -> httpx2.Response:
        """Authenticated request: a 401 means the session ended, raised as RemoteAuthError, or the execution lasted
        longer than JOB_MAX_DURATION, raised as RemoteExecutionError. When `retry`, a network error or a
        _JOB_RETRIED_STATUSES status is retried with a growing delay for _JOB_RETRY_SECS. Raises RemoteStopped when
        `stoppable` and should_stop says so, RemoteRequestError once the retries are exhausted. `timeout`, if given,
        replaces the client's for this request."""

        url = self._remote.address.build_url(route)
        deadline = time.monotonic() + _JOB_RETRY_SECS
        delay = 1.0

        def wait_before_retry(secs: float) -> float:
            """Waits `secs` then returns the next delay, doubled up to 10 s"""
            self._wait_unless_stopped(secs)
            return min(secs * 2, 10.0)

        while True:
            try:
                response = self._send(method, url, body, stoppable, timeout)
            except httpx2.RequestError as e:
                if not retry or time.monotonic() + delay > deadline:
                    msg = N_("Connection to {remote} lost during the execution: {error}")
                    error = translatable_err(
                        RemoteRequestError, msg, remote=self._remote.id, error=connection_error(e)
                    )
                    log(error, logging.WARNING)
                    raise error from e

                log(f"Request to {self._remote.id} failed, retried in {delay:g} s: {e}", logging.WARNING)
                delay = wait_before_retry(delay)

                continue

            if response.status_code == httpx2.codes.UNAUTHORIZED:
                if self._job_token_expired():
                    hours = f"{JOB_MAX_DURATION.total_seconds() / 3600:g}"
                    msg = N_("Execution on {remote} stopped: it lasted more than {hours} h, the maximum")
                    raise translatable_err(RemoteExecutionError, msg, remote=self._remote.id, hours=hours)

                # process can't sign in: only the UI's holds a refresh token, see Remote.ensure_session()
                msg = N_("Session on {remote} ended during the execution: sign in again and run it again")
                raise translatable_err(RemoteAuthError, msg, remote=self._remote.id)

            status = response.status_code
            if not retry or status not in _JOB_RETRIED_STATUSES or time.monotonic() + delay > deadline:
                return response

            log(f"{self._remote.id} answered HTTP {status}, retried in {delay:g} s", logging.WARNING)
            delay = wait_before_retry(delay)

    def _send(
        self, method: str, url: str, body: dict | None, stoppable: bool, timeout: float | None = None
    ) -> httpx2.Response:
        """Sends the request: when `stoppable` from the worker thread, should_stop checked meanwhile.
        `timeout`, if given, replaces the client's for this request."""
        headers = self._auth_headers
        request_timeout = httpx2.USE_CLIENT_DEFAULT if timeout is None else timeout
        if not stoppable:
            return self._http_client.request(method, url, json=body, headers=headers, timeout=request_timeout)

        future = self._worker.submit(
            self._http_client.request, method, url, json=body, headers=headers, timeout=request_timeout
        )
        while True:
            done, _not_done = wait({future}, timeout=_STOP_CHECK_SECS)
            if done:
                return future.result()
            self._check_stop()

    def _wait_unless_stopped(self, secs: float) -> None:
        """Waits `secs`, raising RemoteStopped as soon as should_stop says so"""
        end = time.monotonic() + secs
        while (remaining := end - time.monotonic()) > 0:
            self._check_stop()
            time.sleep(min(remaining, _STOP_CHECK_SECS))

    def _check_stop(self) -> None:
        if self._should_stop():
            raise RemoteStopped(f"Execution on {self._remote.id} stopped")

    # ------------------------------------------------------------------------------------------
    # responses
    # ------------------------------------------------------------------------------------------
    def _read_data(self, response: httpx2.Response) -> dict[str, Any]:
        """Decoded JSON of a successful /jobs response. Raises RemoteHTTPStatusError for an error status, and
        RemoteExecutionError for a job the server doesn't know anymore or a body that isn't a /jobs response."""
        try:
            response.raise_for_status()
        except httpx2.HTTPStatusError as e:
            if (https_error := https_required_error(self._remote.id, e.response)) is not None:
                raise https_error from e
            if e.response.status_code == httpx2.codes.NOT_FOUND and self.id is not None:
                msg = N_("Execution lost by {remote}: the server restarted, or the job was abandoned")
                raise translatable_err(RemoteExecutionError, msg, remote=self._remote.id) from e

            raise RemoteHTTPStatusError(detail_from_response(e.response, str(e))) from e

        unexpected = N_("Unexpected response from {remote}")
        try:
            job_data = response.json()
        except ValueError as e:  # e.g. a page of a proxy
            raise translatable_err(RemoteExecutionError, unexpected, remote=self._remote.id) from e

        if not isinstance(job_data, dict) or JobKey.STATUS not in job_data:
            raise translatable_err(RemoteExecutionError, unexpected, remote=self._remote.id)

        return job_data

    def _status_error(self, job_data: dict[str, Any]) -> RemoteExecutionError:
        """Error of a JobStatus.ERROR or JobStatus.CANCELLED response, or of a status not expected there. A
        cancellation tells its message if the server gave one, e.g. for a stop by an admin."""
        error = job_data.get(JobKey.ERROR) or {}

        if job_data[JobKey.STATUS] == JobStatus.ERROR:
            return RemoteExecutionError(f"{error.get('type')}: {error.get('message')}")

        if job_data[JobKey.STATUS] != JobStatus.CANCELLED:  # status not expected at this point
            msg = N_("Unexpected status {status} from {remote}")
            return translatable_err(RemoteExecutionError, msg, status=job_data[JobKey.STATUS], remote=self._remote.id)

        if detail := error.get("message"):
            msg = N_("Execution cancelled on {remote}: {detail}")
            return translatable_err(RemoteExecutionError, msg, remote=self._remote.id, detail=detail)

        return translatable_err(RemoteExecutionError, N_("Execution cancelled on {remote}"), remote=self._remote.id)


class RemoteCursor:
    """Wraps the row iterator from RemoteServer.execute() with the columns already parsed out.
    Lets QueryExecute read `.description` the same way as a local cursor's `.description`"""

    def __init__(self, col_names: tuple[str, ...], rows: Generator[tuple]) -> None:
        self._col_names: tuple[str, ...] = col_names
        self._rows: Generator[tuple] = rows

    def __iter__(self) -> Generator[tuple]:
        return self._rows

    @property
    def description(self) -> tuple[Any, ...]:
        """Describes columns the same way a local cursor's `.description` would.
        Only column names are available - other fields are always None."""
        return tuple((col_name, None, None, None, None, None, None) for col_name in self._col_names)
