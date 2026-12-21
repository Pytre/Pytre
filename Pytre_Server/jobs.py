"""Executions of the client's queries by jobs: a call starts the execution, the client waits for its end with short
calls, then reads the result by numbered batches. No response lasts more than about JOB_WAIT_SECS: a network device
holding a response until it's complete, or cutting a connection without traffic, can't break a long execution."""

import asyncio
import json
import logging
import secrets
import time
import traceback
from collections import deque
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from Pytre_Core.logs_central import ExecutionLogEntry, ServerDriven
from Pytre_Core.remote_protocol import JOB_ABANDON_SECS, JOB_WAIT_SECS, Batch, JobKey, JobStatus, error_payload
from Pytre_Core.sql_query.query_drivers_server import (
    AsyncSqlConnectionError,
    AsyncSqlDriver,
    AsyncSqlExecutionError,
    AsyncSqlResult,
)
from Pytre_Core.utils import log as _log

try:
    from compression import zstd
except ImportError:  # optional module, can be missing from a Python built without libzstd
    zstd = None


BATCH_ENCODING = "zstd"  # Content-Encoding of the batches, for a client announcing it, see Job
ZSTD_AVAILABLE = zstd is not None

CLEANUP_INTERVAL_SECS = 10  # how often abandoned jobs are looked for
CLOSE_ALL_SECS = 10  # at shutdown, longest wait for the jobs to give their connections back
ENDED_KEEP_SECS = 15 * 60  # how long the ended jobs stay listed in the web administration


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


class JobNotFound(LookupError):
    """Unknown job, or a job of another user"""


class JobSequenceError(Exception):
    """A batch asked before the end of the execution, or neither the last one sent nor the next one"""


class JobStopped(Exception):
    """A job stopped by an admin"""

    def __init__(self) -> None:
        super().__init__("Stopped by an administrator")


class JobEnd(StrEnum):
    """How a job ended, as listed in the web admin"""

    READ = "read"  # its result fully read
    FAILED = "failed"  # its execution or the reading of its result failed
    CANCELLED = "cancelled"  # stopped by its client before its end
    ABANDONED = "abandoned"  # nothing asked for since JOB_ABANDON_SECS
    STOPPED = "stopped"  # stopped by an admin

    @property
    def label(self) -> str:
        labels: dict[JobEnd, str] = {
            JobEnd.READ: "Fully read",
            JobEnd.FAILED: "Failed",
            JobEnd.CANCELLED: "Stopped by the client",
            JobEnd.ABANDONED: "Abandoned",
            JobEnd.STOPPED: "Stopped by an admin",
        }
        return labels[self]


@dataclass(frozen=True)
class JobView:
    """A job as listed in the web admin at a given moment: dates rather than durations, so that it only changes
    when something happens to the job"""

    id: str
    username: str
    user_display_name: str
    client_ip: str | None
    query_id: str
    server_id: str
    parameters: dict[str, str]
    started_at: datetime
    executed_at: datetime | None  # end of its execution on the SQL server
    last_response_at: datetime  # end of the last response to its client
    client_waiting: bool  # a request of its client in progress
    nb_rows: int  # rows read from the SQL server
    status: JobStatus | None  # None once ended
    fully_read: bool
    end: JobEnd | None  # set from its removal from the registry
    ended_at: datetime | None
    error: str | None

    @property
    def short_id(self) -> str:
        """Enough to tell a job apart in the logs and the web administration"""
        return job_short_id(self.id)

    def to_dict(self) -> dict[str, Any]:
        """The view ready for JSON, for the web admin: dates in ISO 8601, with its short id and the label of its end"""
        fields = {key: val.isoformat() if isinstance(val, datetime) else val for key, val in asdict(self).items()}
        extras = {"short_id": self.short_id, "end_label": self.end.label if self.end else None}
        return fields | extras

    @classmethod
    def from_job(cls, job: Job, end: JobEnd | None = None, ended_at: datetime | None = None) -> JobView:
        """`job` in progress, stopping once `end` is set, or ended at `ended_at`"""
        entry = job.log_entry
        return cls(
            id=job.id,
            username=job.username,
            user_display_name=entry.user_display_name,
            client_ip=job.client_ip,
            query_id=entry.query_id,
            server_id=entry.server_id,
            parameters=entry.parameters,
            started_at=entry.start,
            executed_at=job.executed_at,
            last_response_at=job.last_response_at,
            client_waiting=job.active_requests > 0,
            nb_rows=job.nb_rows,
            status=None if ended_at else job.status,
            fully_read=job.fully_read,
            end=end,
            ended_at=ended_at,
            error=job.error["message"] if job.error else None,
        )


class JobRegistry:
    """The jobs in progress, by id. A job deleted by its user, abandoned or stopped by an admin is removed at once and
    closed in the background: nobody waits for a running query to give its connection back. It's listed as stopping
    meanwhile, then as ended for ENDED_KEEP_SECS. The client of a job stopped by an admin is told so until then."""

    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._closing: dict[asyncio.Task, tuple[Job, JobEnd]] = {}  # by closing task, ref to avoid garbage collection
        self._ended: deque[JobView] = deque()  # oldest first
        self._stopped: dict[str, str] = {}  # jobs stopped by an admin, id with username, forgotten with their view

    def __len__(self) -> int:
        return len(self._jobs)

    def running(self) -> list[JobView]:
        """The jobs in progress, the stopping ones among them, oldest first"""
        views = [JobView.from_job(job) for job in self._jobs.values()]
        views += [JobView.from_job(job, end) for job, end in self._closing.values()]
        return sorted(views, key=lambda view: view.started_at)

    def ended(self) -> list[JobView]:
        """The jobs ended for ENDED_KEEP_SECS at most, latest first"""
        return list(reversed(self._ended))

    def create(
        self,
        log_entry: ExecutionLogEntry,
        batch_size: int,
        execution_logs: ServerDriven | None,
        driver: AbstractAsyncContextManager[AsyncSqlDriver],
        template: str,
        params: dict[str, Any],
        semaphore: asyncio.Semaphore,
        client_ip: str | None,
        compress: bool = False,
    ) -> Job:
        """Creates and starts a job, see Job.start()"""
        job = Job(log_entry, batch_size, execution_logs, client_ip, compress)
        job.start(driver, template, params, semaphore)
        self._jobs[job.id] = job
        return job

    def get(self, job_id: str, username: str) -> Job:
        """Raises JobStopped if an admin stopped this job of `username`, JobNotFound if it isn't one of their jobs in
        progress"""
        job = self._jobs.get(job_id)
        if job is not None and job.username == username:
            return job

        if self._stopped.get(job_id) == username:
            raise JobStopped()

        raise JobNotFound(job_id)

    def cancel(self, job_id: str, username: str) -> None:
        """Removes and closes the job: stopped, or fully read. Raises JobStopped or JobNotFound like get()."""
        job = self.get(job_id, username)
        cause = self._reached_end(job) or JobEnd.CANCELLED
        self._remove(job, cause)

    def stop(self, job_id: str) -> Job:
        """An admin request to stop a job of any user: removed and closed, its client told so. Raises JobNotFound if
        `job_id` isn't in progress."""
        job = self._jobs.get(job_id)
        if job is None:
            raise JobNotFound(job_id)

        self._stopped[job_id] = job.username
        self._remove(job, JobEnd.STOPPED, JobStopped())

        return job

    async def periodic_cleanup(self) -> None:
        """Cleans up the abandoned jobs and forgets the old ended ones every CLEANUP_INTERVAL_SECS, until cancelled"""
        while True:
            await asyncio.sleep(CLEANUP_INTERVAL_SECS)
            self.cleanup_abandoned()
            self.prune_ended()

    def cleanup_abandoned(self, now: float | None = None) -> int:
        """Removes and closes the jobs nothing was asked for since JOB_ABANDON_SECS. Returns how many."""
        now = time.monotonic() if now is None else now
        abandoned = [job for job in self._jobs.values() if job.is_abandoned(now)]
        for job in abandoned:
            if job.fully_read:  # e.g. the client closed right after reading it: nothing was lost
                msg = f"Job {job.short_id} of '{job.username}' fully read, end not acknowledged "
                msg += f"within {JOB_ABANDON_SECS} s"
                log(msg, logging.INFO)
            else:
                msg = f"Job {job.short_id} of '{job.username}' abandoned, nothing asked for {JOB_ABANDON_SECS} s"
                log(msg, logging.WARNING)
            self._remove(job, self._reached_end(job) or JobEnd.ABANDONED)
        return len(abandoned)

    def prune_ended(self, now: datetime | None = None) -> None:
        """Forgets the jobs ended more than ENDED_KEEP_SECS ago: the client of one stopped by an admin then gets
        JobNotFound"""
        oldest_kept = (now or datetime.now(UTC)) - timedelta(seconds=ENDED_KEEP_SECS)
        while self._ended:
            ended_at = self._ended[0].ended_at
            assert ended_at is not None  # set by _remove()
            if ended_at >= oldest_kept:
                break
            self._stopped.pop(self._ended.popleft().id, None)

    async def close_all(self) -> None:
        """At shutdown: closes every job, waiting at most CLOSE_ALL_SECS for them to give their connections back"""
        jobs = list(self._jobs.values())
        self._jobs.clear()
        closing = {asyncio.ensure_future(job.close()) for job in jobs} | set(self._closing)
        if not closing:
            return

        _done, pending = await asyncio.wait(closing, timeout=CLOSE_ALL_SECS)
        if pending:
            log(f"{len(pending)} job(s) still closing at shutdown, a query may still be running", logging.WARNING)

    def _remove(self, job: Job, end: JobEnd, error: Exception | None = None) -> None:
        """Removes and closes the job in the background, `error` told to its client, see Job.close()"""
        del self._jobs[job.id]
        task = asyncio.create_task(job.close(error))
        self._closing[task] = (job, end)

        def after_closing(_task: asyncio.Task) -> None:
            """Once a job is closed add it to _ended"""
            del self._closing[task]
            self._ended.append(JobView.from_job(job, end, ended_at=datetime.now(UTC)))

        task.add_done_callback(after_closing)

    @staticmethod
    def _reached_end(job: Job) -> JobEnd | None:
        """How the job ended by itself, failed or fully read: removing it then only acknowledges it"""
        if job.status is JobStatus.ERROR:
            return JobEnd.FAILED
        if job.fully_read:
            return JobEnd.READ
        return None


@dataclass(frozen=True)
class JobAnswer:
    """Body of a response of /jobs, and its Content-Encoding if it's compressed"""

    body: bytes
    content_encoding: str | None = None


@dataclass(frozen=True)
class _EncodedBatch:
    """A batch ready to be sent, kept as is to be sent again if asked again"""

    n: int
    answer: JobAnswer
    last: bool

    def is_asked_again_by(self, n: int) -> bool:
        """Whether asking for batch `n` asks for this one again, its response lost on its way to the client"""
        return n == self.n and self.n > 0

    def is_followed_by(self, n: int) -> bool:
        """Whether batch `n` is the one to send after this one"""
        return not self.last and n == self.n + 1


class Job:
    """A query executed for a user, then read by batches of `batch_size` rows, each one only once the client asked
    for the previous one. Holds its driver and the user's execution slot until its result is fully read, it fails or
    it's closed. Keeps at most two batches: the last one sent, sent again if asked again after a lost response, and
    the next one, prepared while the client handles the current one.
    With `compress`, the batches are compressed in BATCH_ENCODING, if this Python has the module."""

    def __init__(
        self,
        log_entry: ExecutionLogEntry,
        batch_size: int,
        execution_logs: ServerDriven | None,
        client_ip: str | None,
        compress: bool = False,
    ) -> None:
        self.id: str = secrets.token_urlsafe(nbytes=24)
        self.username: str = log_entry.user_id
        self.client_ip: str | None = client_ip
        self.log_entry: ExecutionLogEntry = log_entry
        self.batch_size: int = batch_size
        self.execution_logs: ServerDriven | None = execution_logs
        self.nb_rows: int = 0
        self.compress: bool = compress  # not done if the zstd module is missing, see _encode_batch()
        self.executed_at: datetime | None = None  # end of execution on the SQL server

        self._to_release: AsyncExitStack[bool | None] = AsyncExitStack()  # driver used and user semaphore
        self._execution: asyncio.Task[None] | None = None
        self._result: AsyncSqlResult | None = None
        self._error: dict[str, str] | None = None

        self._latest_sent: _EncodedBatch = _EncodedBatch(n=0, answer=JobAnswer(b""), last=False)  # batch 0
        self._next_preparation: asyncio.Task[_EncodedBatch | None] | None = None  # preparation of next batch

        self._lock = asyncio.Lock()  # one batch request at a time, e.g. a retry while the first one still waits
        self._cancelled = asyncio.Event()  # wakes up the waiting requests, see close()
        self._releasing: asyncio.Task[None] | None = None  # the release, done once whoever asks first, see _release()
        self._closing: asyncio.Task[None] | None = None  # the closing, done once whoever asks first, see close()

        self.active_requests: int = 0
        self.last_response_end: float = time.monotonic()
        self.last_response_at: datetime = log_entry.start  # end of the last response to client

    @property
    def short_id(self) -> str:
        """Enough to tell a job apart in the logs and the web administration"""
        return job_short_id(self.id)

    @property
    def status(self) -> JobStatus:
        if self._cancelled.is_set():
            return JobStatus.CANCELLED
        if self._error is not None:
            return JobStatus.ERROR
        if self._execution is None or not self._execution.done():
            return JobStatus.RUNNING
        return JobStatus.READY

    @property
    def batches_sent(self) -> int:
        """Number of batches sent, 0 before the first one"""
        return self._latest_sent.n

    @property
    def fully_read(self) -> bool:
        """Whether its last batch was sent: only the acknowledgment of the client is missing"""
        return self._latest_sent.last

    @property
    def error(self) -> dict[str, str] | None:
        """What's told to the client of a failed or stopped job, see error_payload()"""
        return self._error

    @staticmethod
    def json_response(
        status: JobStatus, error: dict[str, str] | None = None, extra: dict[str, Any] | None = None
    ) -> JobAnswer:
        """JSON response of /jobs that carries no batch: a status, an error, or the job's id at its creation.
        Never compressed: a few dozen bytes. A response carrying a batch is _encode_batch()'s."""
        body: dict[str, Any] = {JobKey.STATUS: status} | (extra or {})
        if error is not None:
            body[JobKey.ERROR] = error
        return JobAnswer(body=json.dumps(body, separators=(",", ":")).encode())

    # ------------------------------------------------------------------------------------------
    # execution
    # ------------------------------------------------------------------------------------------
    def start(
        self,
        driver: AbstractAsyncContextManager[AsyncSqlDriver],
        template: str,
        params: dict[str, Any],
        semaphore: asyncio.Semaphore,
    ) -> None:
        """Starts the execution on `driver`, ServerResources.use_driver() entered by the job so a reload of the
        servers doesn't disconnect it meanwhile. Takes over `semaphore`, already acquired: released once the job
        holds nothing anymore."""
        self._to_release.callback(semaphore.release)
        self._execution = asyncio.create_task(self._execute(driver, template, params))

    async def _execute(
        self, driver_context: AbstractAsyncContextManager[AsyncSqlDriver], template: str, params: dict[str, Any]
    ) -> None:
        try:
            driver = await self._to_release.enter_async_context(driver_context)
            self._result = await driver.execute(template, params)
        except Exception as e:
            self.executed_at = datetime.now(UTC)
            self._fail(e, step="execution")
            await self._release()
            return

        self.executed_at = datetime.now(UTC)
        self._next_preparation = asyncio.create_task(self._prepare_batch(1))  # prepare first batch

    async def wait_status(self) -> JobAnswer:
        """Response telling the job's status, once the execution is over or at most JOB_WAIT_SECS later"""
        if self._execution is not None:
            await self._wait_for(self._execution)
        return self.json_response(self.status, self._error)

    # ------------------------------------------------------------------------------------------
    # batches
    # ------------------------------------------------------------------------------------------
    async def get_batch(self, n: int) -> JobAnswer:
        """Response carrying batch `n`: asking for it acknowledges batch n - 1, which is let go, and the preparation
        of batch n + 1 starts. The last batch sent is sent again if asked again. Answers JobStatus.PENDING if batch
        `n` isn't ready within JOB_WAIT_SECS, its preparation goes on. Raises JobSequenceError for another `n`, or
        before the end of the execution."""
        async with self._lock:
            # the job must be ready: its execution over, neither failed nor cancelled
            if self.status is JobStatus.RUNNING:
                raise JobSequenceError("The execution isn't over")

            if self.status is not JobStatus.READY:
                return self.json_response(self.status, self._error)

            # if asked again return the batch sent most recently: its response was lost
            if self._latest_sent.is_asked_again_by(n):
                return self._latest_sent.answer

            # otherwise only the next batch can be asked for
            preparation = self._next_preparation

            if not self._latest_sent.is_followed_by(n) or preparation is None:
                raise JobSequenceError(f"Batch {n} can't be asked for after batch {self._latest_sent.n}")

            # wait for preparation: PENDING if not ready within JOB_WAIT_SECS, it goes on meanwhile
            if not await self._wait_for(preparation):
                job_status = JobStatus.PENDING if self.status is JobStatus.READY else self.status
                return self.json_response(job_status, self._error)

            if self.status is not JobStatus.READY:  # cancelled meanwhile, or the reading failed
                return self.json_response(self.status, self._error)

            prepared = preparation.result()
            if prepared is None:  # the reading failed, see _prepare_batch(): its error is the job's
                return self.json_response(JobStatus.ERROR, self._error)

            # once ready, keep the batch to send it again if asked again, and start preparing the next one
            self._latest_sent = prepared
            self._next_preparation = None if prepared.last else asyncio.create_task(self._prepare_batch(n + 1))

            return prepared.answer

    async def _prepare_batch(self, n: int) -> _EncodedBatch | None:
        """Reads and encodes batch `n`. After the last one, logs the execution and frees what the job holds.
        On a failure, sets the job's error and returns None."""
        assert self._result is not None
        try:
            rows = await self._result.fetch(self.batch_size)
            last = len(rows) < self.batch_size  # a full batch may be followed by an empty last one
            columns = self._result.columns() if n == 1 else None
            answer = await asyncio.to_thread(self._encode_batch, Batch(n, rows, last, columns))  # thousands of rows
        except Exception as e:
            self._fail(e, step=f"batch {n}")
            await self._release()
            return None

        self.nb_rows += len(rows)
        if last:
            self._log_execution()  # before an await: a job closed meanwhile still logs a fully read result
            await self._release()

        return _EncodedBatch(n=n, answer=answer, last=last)

    def _encode_batch(self, batch: Batch) -> JobAnswer:
        """Response carrying `batch`, compressed once here to be sent again as is"""
        body = batch.encode()

        if not self.compress or zstd is None:
            return JobAnswer(body=body)

        return JobAnswer(body=zstd.compress(body), content_encoding=BATCH_ENCODING)

    # ------------------------------------------------------------------------------------------
    # requests, to detect an abandoned job
    # ------------------------------------------------------------------------------------------
    def begin_request(self) -> None:
        self.active_requests += 1

    def end_request(self) -> None:
        """Once the response is sent, or the request failed"""
        self.active_requests -= 1
        self.last_response_end = time.monotonic()
        self.last_response_at = datetime.now(UTC)

    def is_abandoned(self, now: float | None = None) -> bool:
        """Whether nothing was asked for since JOB_ABANDON_SECS, no request running: `now` from time.monotonic()"""
        now = time.monotonic() if now is None else now
        return self.active_requests == 0 and now - self.last_response_end > JOB_ABANDON_SECS

    # ------------------------------------------------------------------------------------------
    # end of the job
    # ------------------------------------------------------------------------------------------
    async def close(self, error: Exception | None = None) -> None:
        """Stops the job: cancels what's running, then frees what it holds. `error`, e.g. an admin's stop, is told to
        its client if it has none yet. Idempotent, never raises."""
        if error is not None and self._error is None:
            self._error = error_payload(error)

        self._cancelled.set()
        if self._closing is None:
            self._closing = asyncio.create_task(self._close_now())
        await asyncio.shield(self._closing)  # a cancelled caller doesn't stop the closing

    async def _close_now(self) -> None:
        running = [task for task in (self._execution, self._next_preparation) if task is not None]
        for task in running:
            task.cancel()  # each driver closes its result on a cancellation, see query_drivers_server
        await asyncio.gather(*running, return_exceptions=True)
        await self._release()

    async def _release(self) -> None:
        """Closes the result, stops using the driver and frees the user's slot: once, whoever asks first"""
        if self._releasing is None:
            self._releasing = asyncio.create_task(self._release_now())
        await asyncio.shield(self._releasing)

    async def _release_now(self) -> None:
        try:
            if self._result is not None:
                await self._result.close()
        except Exception as e:
            log(f"Closing the result of job {self.short_id} failed: {type(e).__name__}: {e}", logging.WARNING)
        finally:
            await self._to_release.aclose()

    async def _wait_for(self, task: asyncio.Task) -> bool:
        """Waits for `task` at most JOB_WAIT_SECS, less if the job gets cancelled. Returns whether `task` is done."""
        cancelled = asyncio.create_task(self._cancelled.wait())
        try:
            await asyncio.wait({task, cancelled}, timeout=JOB_WAIT_SECS, return_when=asyncio.FIRST_COMPLETED)
        finally:
            cancelled.cancel()
        return task.done()

    def _fail(self, error: Exception, step: str) -> None:
        """Sets the job's error, its message prefixed, and logs it"""

        details = ""

        if isinstance(error, AsyncSqlConnectionError):
            prefix, level = "Server unavailable: ", logging.WARNING
        elif isinstance(error, AsyncSqlExecutionError):
            prefix, level = "SQL error: ", logging.ERROR
        else:  # a bug, its traceback logged
            prefix, level = "Unexpected error: ", logging.ERROR
            details = f"\n{traceback.format_exc()}"

        entry = self.log_entry
        msg = f"{prefix}job {self.short_id} of '{self.username}', query '{entry.query_id}' on '{entry.server_id}'"
        log(f"{msg}, {step}: {type(error).__name__}: {error}{details}", level)

        self._error = error_payload(error, prefix)

    def _log_execution(self) -> None:
        if self.execution_logs is None:
            return
        now = datetime.now(self.log_entry.start.tzinfo)
        duration_secs = int((now - self.log_entry.start).total_seconds())
        self.execution_logs.log_execution(replace(self.log_entry, duration_secs=duration_secs, nb_rows=self.nb_rows))


def job_short_id(id: str) -> str:
    """Enough to tell a job apart in the logs and the web administration"""
    return id[:8]
