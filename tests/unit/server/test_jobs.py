"""
Tests for Pytre_Server/jobs.py: executions by jobs, read by batches, without FastAPI.
"""

import asyncio
import json
import logging
import threading
import time
from compression import zstd
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from Pytre_Core.logs_central import ExecutionLogEntry
from Pytre_Core.remote_protocol import JOB_ABANDON_SECS, Batch, JobKey, JobStatus
from Pytre_Core.sql_query.query_drivers_server import AsyncSqlConnectionError, AsyncSqlExecutionError
from Pytre_Server import jobs as jobs_module
from Pytre_Server.jobs import BATCH_ENCODING, Job, JobAnswer, JobNotFound, JobRegistry, JobSequenceError


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def short_wait(monkeypatch):
    """A response waits 50 ms at most instead of JOB_WAIT_SECS"""
    monkeypatch.setattr(jobs_module, "JOB_WAIT_SECS", 0.05)


class _FakeResult:
    """Minimal stand-in for AsyncSqlResult - fetch(n) returns the next n rows, after `fetch_delay`, or raises
    `fetch_error`"""

    def __init__(
        self, rows: list[tuple], columns: list[str], fetch_delay: float = 0, fetch_error: Exception | None = None
    ):
        self._rows = rows
        self._columns = columns
        self._fetch_delay = fetch_delay
        self._fetch_error = fetch_error
        self._position = 0
        self.fetch_sizes: list[int] = []
        self.closed = False

    def columns(self) -> list[str]:
        return self._columns

    async def fetch(self, n: int) -> list[tuple]:
        self.fetch_sizes.append(n)
        await asyncio.sleep(self._fetch_delay)
        if self._fetch_error is not None:
            raise self._fetch_error
        batch = self._rows[self._position : self._position + n]
        self._position += len(batch)
        return batch

    async def close(self) -> None:
        self.closed = True


class _FakeDriver:
    """Minimal stand-in for AsyncSqlDriver - execute() gives `result` after `delay`, or raises `error`"""

    def __init__(self, result: _FakeResult, delay: float = 0, error: Exception | None = None):
        self._result = result
        self._delay = delay
        self._error = error
        self.cancelled = False

    async def execute(self, template: str, params: dict) -> _FakeResult:
        try:
            await asyncio.sleep(self._delay)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        if self._error is not None:
            raise self._error
        return self._result


class _FakeDriverContext(AbstractAsyncContextManager):
    """Stands for ServerResources.use_driver(server): tells whether the job entered it and left it"""

    def __init__(self, driver: _FakeDriver):
        self.driver = driver
        self.entered = False
        self.exited = False

    async def __aenter__(self) -> _FakeDriver:
        self.entered = True
        return self.driver

    async def __aexit__(self, *exc_info) -> None:
        self.exited = True


def _log_entry(user_id: str = "u1") -> ExecutionLogEntry:
    return ExecutionLogEntry(
        server_id="SRV1",
        user_id=user_id,
        user_display_name="User One",
        query_id="Q1",
        start=datetime.now(UTC),
        parameters={"@p": "1"},
    )


class _Started:
    """A job started on fake resources, and those resources"""

    def __init__(self, job: Job, semaphore: asyncio.Semaphore, context: _FakeDriverContext, result: _FakeResult):
        self.job = job
        self.semaphore = semaphore
        self.context = context
        self.result = result

    @property
    def freed(self) -> bool:
        """The driver is no longer used and the user's slot is free again"""
        return self.context.exited and not self.semaphore.locked()


async def _start(
    rows: list[tuple] | None = None,
    batch_size: int = 2,
    execute_delay: float = 0,
    execute_error: Exception | None = None,
    fetch_delay: float = 0,
    fetch_error: Exception | None = None,
    execution_logs: Mock | None = None,
    compress: bool = False,
) -> _Started:
    result = _FakeResult(rows or [], ["id"], fetch_delay=fetch_delay, fetch_error=fetch_error)
    context = _FakeDriverContext(_FakeDriver(result, delay=execute_delay, error=execute_error))
    semaphore = asyncio.Semaphore(1)
    await semaphore.acquire()

    job = Job(_log_entry(), batch_size, execution_logs, compress)
    job.start(context, "SELECT 1", {}, semaphore)
    return _Started(job, semaphore, context, result)


def _decoded(answer: JobAnswer) -> dict:
    """JSON of `answer`, decompressed as the client's HTTP library does"""
    body = zstd.decompress(answer.body) if answer.content_encoding == BATCH_ENCODING else answer.body
    return json.loads(body)


async def _status(job: Job) -> dict:
    return _decoded(await job.wait_status())


async def _batch(job: Job, n: int) -> dict:
    return _decoded(await job.get_batch(n))


async def _ready(started: _Started) -> _Started:
    assert (await _status(started.job))[JobKey.STATUS] == JobStatus.READY
    return started


# ------------------------------------------------------------------------------
# Execution
# ------------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.anyio
async def test_status_is_running_until_the_execution_is_over():
    started = await _start(execute_delay=0.2)

    assert (await _status(started.job))[JobKey.STATUS] == JobStatus.RUNNING
    await asyncio.sleep(0.2)
    assert (await _status(started.job))[JobKey.STATUS] == JobStatus.READY


@pytest.mark.unit
@pytest.mark.anyio
async def test_the_driver_is_used_from_the_start_of_the_execution():
    started = await _start(execute_delay=0.2)

    await _status(started.job)

    assert started.context.entered and not started.context.exited


@pytest.mark.unit
@pytest.mark.anyio
@pytest.mark.parametrize(
    "error, prefix",
    [
        (AsyncSqlConnectionError("refused"), "Server unavailable: "),
        (AsyncSqlExecutionError("Invalid object name"), "SQL error: "),
        (RuntimeError("boom"), "Unexpected error: "),
    ],
    ids=["connection", "sql", "unexpected"],
)
async def test_a_failed_execution_reports_its_classified_error_and_frees_everything(error, prefix):
    started = await _start(execute_error=error)

    body = await _status(started.job)

    assert body[JobKey.STATUS] == JobStatus.ERROR
    assert body[JobKey.ERROR] == {"type": type(error).__name__, "message": f"{prefix}{error}"}
    assert started.freed


# ------------------------------------------------------------------------------
# Batches
# ------------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.anyio
async def test_batches_are_read_in_sequence_with_the_columns_in_the_first_one_only():
    started = await _ready(await _start(rows=[(1,), (2,), (3,)]))

    first = await _batch(started.job, 1)
    second = await _batch(started.job, 2)

    assert (first[JobKey.COLUMNS], first[JobKey.ROWS], first[JobKey.LAST]) == (["id"], [[1], [2]], False)
    assert JobKey.COLUMNS not in second
    assert (second[JobKey.ROWS], second[JobKey.LAST]) == ([[3]], True)
    assert started.result.fetch_sizes == [2, 2]


@pytest.mark.unit
@pytest.mark.anyio
async def test_a_full_batch_may_be_followed_by_an_empty_last_one():
    started = await _ready(await _start(rows=[(1,), (2,)]))

    assert (await _batch(started.job, 1))[JobKey.LAST] is False
    assert (await _batch(started.job, 2))[JobKey.ROWS] == []


@pytest.mark.unit
@pytest.mark.anyio
async def test_an_empty_result_has_a_single_batch_with_its_columns():
    started = await _ready(await _start(rows=[]))

    body = await _batch(started.job, 1)

    assert (body[JobKey.COLUMNS], body[JobKey.ROWS], body[JobKey.LAST]) == (["id"], [], True)


@pytest.mark.unit
@pytest.mark.anyio
async def test_the_last_batch_sent_is_sent_again_if_asked_again():
    """The response may have been lost on its way to the client"""
    started = await _ready(await _start(rows=[(1,), (2,), (3,)]))

    first = await started.job.get_batch(1)

    assert await started.job.get_batch(1) == first


@pytest.mark.unit
@pytest.mark.anyio
async def test_the_next_batch_is_prepared_while_the_client_handles_the_current_one():
    started = await _ready(await _start(rows=[(1,), (2,), (3,)]))

    await _batch(started.job, 1)
    await asyncio.sleep(0.01)

    assert len(started.result.fetch_sizes) == 2


@pytest.mark.unit
@pytest.mark.anyio
async def test_a_batch_not_ready_in_time_is_pending_then_sent_once_ready():
    started = await _ready(await _start(rows=[(1,)], fetch_delay=0.2))

    assert (await _batch(started.job, 1))[JobKey.STATUS] == JobStatus.PENDING
    await asyncio.sleep(0.2)
    assert (await _batch(started.job, 1))[JobKey.STATUS] == JobStatus.OK


@pytest.mark.unit
@pytest.mark.anyio
async def test_a_batch_asked_before_the_end_of_the_execution_is_refused():
    started = await _start(execute_delay=0.2)

    with pytest.raises(JobSequenceError):
        await started.job.get_batch(1)


@pytest.mark.unit
@pytest.mark.anyio
@pytest.mark.parametrize("asked", [[2], [1, 3], [1, 2, 3]], ids=["skipped", "ahead", "after_the_last"])
async def test_a_batch_neither_the_last_sent_nor_the_next_one_is_refused(asked):
    started = await _ready(await _start(rows=[(1,), (2,), (3,)]))

    for n in asked[:-1]:
        await _batch(started.job, n)

    with pytest.raises(JobSequenceError):
        await started.job.get_batch(asked[-1])


@pytest.mark.unit
@pytest.mark.anyio
async def test_a_failed_reading_reports_its_error_and_frees_everything():
    """The first batch is read as soon as the execution is over: its failure is the job's status already"""
    started = await _start(rows=[(1,)], fetch_error=AsyncSqlExecutionError("conversion failed"))
    await asyncio.sleep(0.01)

    status, batch = await _status(started.job), await _batch(started.job, 1)

    assert status == batch
    assert batch[JobKey.STATUS] == JobStatus.ERROR
    assert batch[JobKey.ERROR]["message"] == "SQL error: conversion failed"
    assert started.result.closed and started.freed


@pytest.mark.unit
@pytest.mark.anyio
async def test_a_value_json_can_not_encode_reports_an_unexpected_error():
    started = await _start(rows=[(b"bytes",)])
    await asyncio.sleep(0.01)

    body = await _batch(started.job, 1)

    assert body[JobKey.STATUS] == JobStatus.ERROR
    assert body[JobKey.ERROR]["type"] == "TypeError"


@pytest.mark.unit
@pytest.mark.anyio
async def test_a_batch_is_encoded_outside_the_event_loop(monkeypatch):
    """Encoding thousands of rows would hold up every other request meanwhile"""
    encoding_threads: list[threading.Thread] = []
    encode = Batch.encode

    def recording_encode(batch: Batch) -> bytes:
        encoding_threads.append(threading.current_thread())
        return encode(batch)

    monkeypatch.setattr(Batch, "encode", recording_encode)
    started = await _ready(await _start(rows=[(1,)]))

    assert (await _batch(started.job, 1))[JobKey.ROWS] == [[1]]
    assert encoding_threads and threading.current_thread() not in encoding_threads


@pytest.mark.unit
@pytest.mark.anyio
@pytest.mark.parametrize("n", [1, 2])
async def test_a_job_asked_to_compress_sends_its_batches_in_zstd(n):
    """Once decompressed, the very JSON a job not compressing sends"""
    compressed = await _ready(await _start(rows=[(1,), (2,), (3,)], compress=True))
    plain = await _ready(await _start(rows=[(1,), (2,), (3,)]))
    for job in (compressed.job, plain.job):
        for previous in range(1, n):
            await job.get_batch(previous)

    answer, plain_answer = await compressed.job.get_batch(n), await plain.job.get_batch(n)

    assert answer.content_encoding == BATCH_ENCODING == "zstd"
    assert zstd.decompress(answer.body) == plain_answer.body
    assert plain_answer.content_encoding is None
    assert json.loads(plain_answer.body)[JobKey.STATUS] == JobStatus.OK


@pytest.mark.unit
@pytest.mark.anyio
async def test_a_compressed_batch_asked_again_is_sent_again_as_is():
    started = await _ready(await _start(rows=[(1,), (2,), (3,)], compress=True))

    first = await started.job.get_batch(1)

    assert await started.job.get_batch(1) is first


@pytest.mark.unit
@pytest.mark.anyio
async def test_the_answers_carrying_no_batch_are_never_compressed():
    """A status, a pending batch, an error: a few dozen bytes"""
    running = await _start(execute_delay=0.2, compress=True)
    pending = await _ready(await _start(rows=[(1,)], fetch_delay=0.2, compress=True))
    failed = await _start(rows=[(1,)], fetch_error=AsyncSqlExecutionError("conversion failed"), compress=True)
    await asyncio.sleep(0.01)

    answers = [await running.job.wait_status(), await pending.job.get_batch(1), await failed.job.get_batch(1)]

    assert [answer.content_encoding for answer in answers] == [None, None, None]
    statuses = [json.loads(answer.body)[JobKey.STATUS] for answer in answers]
    assert statuses == [JobStatus.RUNNING, JobStatus.PENDING, JobStatus.ERROR]
    await running.job.close()
    await pending.job.close()


@pytest.mark.unit
@pytest.mark.anyio
async def test_a_job_asked_to_compress_without_the_zstd_module_sends_plain_json(monkeypatch):
    """compression.zstd is optional in Python 3.14: the batches are then sent as they are"""
    monkeypatch.setattr(jobs_module, "zstd", None)
    started = await _ready(await _start(rows=[(1,)], compress=True))

    answer = await started.job.get_batch(1)

    assert answer.content_encoding is None
    assert json.loads(answer.body)[JobKey.ROWS] == [[1]]


@pytest.mark.unit
@pytest.mark.anyio
async def test_reading_the_last_batch_frees_everything_and_logs_the_execution():
    execution_logs = Mock()
    started = await _ready(await _start(rows=[(1,), (2,), (3,)], execution_logs=execution_logs))

    await _batch(started.job, 1)
    assert not started.freed  # still read

    await _batch(started.job, 2)

    assert started.result.closed and started.freed
    [logged] = [call.args[0] for call in execution_logs.log_execution.call_args_list]
    assert (logged.query_id, logged.user_id, logged.nb_rows) == ("Q1", "u1", 3)


# ------------------------------------------------------------------------------
# End of a job
# ------------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.anyio
async def test_closing_during_the_execution_cancels_it_and_frees_everything():
    started = await _start(execute_delay=10)
    await asyncio.sleep(0)

    await started.job.close()

    assert started.context.driver.cancelled
    assert started.freed
    assert (await _status(started.job))[JobKey.STATUS] == JobStatus.CANCELLED


@pytest.mark.unit
@pytest.mark.anyio
async def test_closing_wakes_up_a_waiting_request(monkeypatch):
    monkeypatch.setattr(jobs_module, "JOB_WAIT_SECS", 5)
    started = await _start(execute_delay=10)
    waiting = asyncio.create_task(started.job.wait_status())
    await asyncio.sleep(0.01)

    begin = time.monotonic()
    await started.job.close()
    body = _decoded(await waiting)

    assert body[JobKey.STATUS] == JobStatus.CANCELLED
    assert time.monotonic() - begin < 1


@pytest.mark.unit
@pytest.mark.anyio
async def test_closing_while_reading_frees_everything():
    started = await _ready(await _start(rows=[(1,), (2,), (3,)], fetch_delay=10))

    await started.job.close()

    assert started.result.closed and started.freed


@pytest.mark.unit
@pytest.mark.anyio
async def test_closing_twice_frees_only_once():
    started = await _start(execute_delay=10)

    await started.job.close()
    await started.job.close()

    assert started.semaphore._value == 1  # released once


# ------------------------------------------------------------------------------
# Abandoned jobs
# ------------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.anyio
async def test_the_progress_of_the_reading_is_known():
    """What the server tells when the client stops or never acknowledges the end"""
    started = await _ready(await _start(rows=[(1,), (2,), (3,)], batch_size=2))
    job = started.job
    assert (job.batches_sent, job.fully_read) == (0, False)

    await _batch(job, 1)
    assert (job.batches_sent, job.fully_read) == (1, False)

    await _batch(job, 2)
    assert (job.batches_sent, job.fully_read) == (2, True)

    await job.close()


@pytest.mark.unit
@pytest.mark.anyio
async def test_a_job_is_abandoned_only_once_nothing_was_asked_for_since_abandon_secs():
    started = await _start()
    now = started.job.last_response_end

    assert not started.job.is_abandoned(now + JOB_ABANDON_SECS - 1)
    assert started.job.is_abandoned(now + JOB_ABANDON_SECS + 1)


@pytest.mark.unit
@pytest.mark.anyio
async def test_a_job_is_never_abandoned_while_a_request_is_running():
    started = await _start()
    started.job.begin_request()

    assert not started.job.is_abandoned(started.job.last_response_end + JOB_ABANDON_SECS + 1)


@pytest.mark.unit
@pytest.mark.anyio
async def test_the_abandon_delay_starts_once_the_response_is_sent():
    started = await _start()
    started.job.begin_request()
    started.job.end_request()

    assert started.job.active_requests == 0
    assert not started.job.is_abandoned(time.monotonic() + JOB_ABANDON_SECS - 1)


# ------------------------------------------------------------------------------
# JobRegistry
# ------------------------------------------------------------------------------


async def _create(
    registry: JobRegistry, user_id: str = "u1", execute_delay: float = 10, compress: bool = False
) -> _Started:
    result = _FakeResult([(1,)], ["id"])
    context = _FakeDriverContext(_FakeDriver(result, delay=execute_delay))
    semaphore = asyncio.Semaphore(1)
    await semaphore.acquire()

    job = registry.create(_log_entry(user_id), 2, None, context, "SELECT 1", {}, semaphore, compress=compress)
    return _Started(job, semaphore, context, result)


async def _background_closings_done() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


@pytest.mark.unit
@pytest.mark.anyio
async def test_registry_finds_a_job_of_its_user_only():
    registry = JobRegistry()
    started = await _create(registry, user_id="u1")

    assert registry.get(started.job.id, "u1") is started.job
    with pytest.raises(JobNotFound):
        registry.get(started.job.id, "u2")
    with pytest.raises(JobNotFound):
        registry.get("unknown", "u1")

    await registry.close_all()


@pytest.mark.unit
@pytest.mark.anyio
@pytest.mark.parametrize("compress", [True, False])
async def test_registry_creates_a_job_compressing_as_asked(compress):
    registry = JobRegistry()
    started = await _create(registry, execute_delay=0, compress=compress)
    await _ready(started)

    assert (await started.job.get_batch(1)).content_encoding == (BATCH_ENCODING if compress else None)

    await registry.close_all()


@pytest.mark.unit
@pytest.mark.anyio
async def test_registry_gives_each_job_an_unpredictable_id():
    registry = JobRegistry()
    first, second = await _create(registry), await _create(registry)

    assert first.job.id != second.job.id
    assert len(first.job.id) >= 32

    await registry.close_all()


@pytest.mark.unit
@pytest.mark.anyio
async def test_registry_cancel_removes_the_job_at_once_and_closes_it_in_the_background():
    registry = JobRegistry()
    started = await _create(registry)

    registry.cancel(started.job.id, "u1")

    assert len(registry) == 0
    await _background_closings_done()
    assert started.freed


@pytest.mark.unit
@pytest.mark.anyio
async def test_registry_cancel_refuses_a_job_of_another_user():
    registry = JobRegistry()
    started = await _create(registry, user_id="u1")

    with pytest.raises(JobNotFound):
        registry.cancel(started.job.id, "u2")

    assert len(registry) == 1
    await registry.close_all()


@pytest.mark.unit
@pytest.mark.anyio
async def test_registry_cleans_up_the_abandoned_jobs_only():
    registry = JobRegistry()
    abandoned, asking = await _create(registry), await _create(registry)
    asking.job.begin_request()

    removed = registry.cleanup_abandoned(now=time.monotonic() + JOB_ABANDON_SECS + 1)

    assert removed == 1
    with pytest.raises(JobNotFound):
        registry.get(abandoned.job.id, "u1")
    assert registry.get(asking.job.id, "u1") is asking.job
    await _background_closings_done()
    assert abandoned.freed

    await registry.close_all()


@pytest.mark.unit
@pytest.mark.anyio
async def test_registry_tells_apart_a_job_fully_read_from_an_abandoned_one(caplog):
    """Fully read: only the client's acknowledgment is missing, e.g. it closed right after, nothing was lost"""
    registry = JobRegistry()
    fully_read = await _create(registry, execute_delay=0)
    assert (await _status(fully_read.job))[JobKey.STATUS] == JobStatus.READY
    await _batch(fully_read.job, 1)  # its single batch, the last one
    abandoned = await _create(registry)

    with caplog.at_level(logging.INFO, logger="Pytre"):
        removed = registry.cleanup_abandoned(now=time.monotonic() + JOB_ABANDON_SECS + 1)

    assert removed == 2
    levels = {r.getMessage().split()[1]: r.levelno for r in caplog.records if "Job " in r.getMessage()}
    assert levels == {fully_read.job.id: logging.INFO, abandoned.job.id: logging.WARNING}
    messages = {r.levelno: r.getMessage() for r in caplog.records if "Job " in r.getMessage()}
    assert "fully read, end not acknowledged" in messages[logging.INFO]
    assert "abandoned, nothing asked for" in messages[logging.WARNING]

    await registry.close_all()


@pytest.mark.unit
@pytest.mark.anyio
async def test_registry_close_all_closes_every_job():
    registry = JobRegistry()
    jobs = [await _create(registry), await _create(registry)]

    await registry.close_all()

    assert len(registry) == 0
    assert all(started.freed for started in jobs)


@pytest.mark.unit
@pytest.mark.anyio
async def test_registry_close_all_waits_close_all_secs_at_most(monkeypatch):
    """A query that can't be interrupted must not hold the server's shutdown"""
    monkeypatch.setattr(jobs_module, "CLOSE_ALL_SECS", 0.05)
    registry = JobRegistry()
    started = await _create(registry)

    async def never_closing() -> None:
        await asyncio.sleep(10)

    monkeypatch.setattr(started.job, "_close_now", never_closing)

    begin = time.monotonic()
    await registry.close_all()

    assert time.monotonic() - begin < 1


@pytest.mark.unit
@pytest.mark.anyio
async def test_registry_periodic_cleanup_runs_until_cancelled(monkeypatch):
    monkeypatch.setattr(jobs_module, "CLEANUP_INTERVAL_SECS", 0.01)
    registry = JobRegistry()
    passes = []
    monkeypatch.setattr(registry, "cleanup_abandoned", lambda: passes.append(1) or 0)

    task = asyncio.create_task(registry.periodic_cleanup())
    await asyncio.sleep(0.05)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert len(passes) >= 2
