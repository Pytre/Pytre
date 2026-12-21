"""Routes of the executions by jobs, see Pytre_Server/jobs.py: a call starts the execution, the client then asks
for its status and for its batches, no response lasting more than about JOB_WAIT_SECS."""

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Request, Response, status
from starlette.types import Receive, Scope, Send

from Pytre_Core.logs_central import ExecutionLogEntry
from Pytre_Core.remote_protocol import JobKey, JobStatus, error_payload
from Pytre_Core.utils import log as _log
from Pytre_Server.jobs import BATCH_ENCODING, Job, JobAnswer, JobNotFound, JobSequenceError, JobStopped
from Pytre_Server.routes.client_auth import job_token, require_access_claims, require_job_token
from Pytre_Server.routes.client_execution import ExecuteRequest, prepare_execution
from Pytre_Server.server_state import ServerState, client_host, get_server_state


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


router = APIRouter(prefix="/jobs")


class _JobResponse(Response):
    """JSON response telling its job once it's fully sent, or its sending failed, see Job.is_abandoned()"""

    media_type = "application/json"

    def __init__(self, job: Job, answer: JobAnswer, status_code: int = status.HTTP_200_OK) -> None:
        headers = {"Content-Encoding": answer.content_encoding} if answer.content_encoding else None
        super().__init__(content=answer.body, status_code=status_code, headers=headers)
        self._job: Job = job

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:  # even if the client went away meanwhile
            self._job.end_request()


async def _answer(
    state: ServerState, job_id: str, username: str, build_answer: Callable[[Job], Awaitable[JobAnswer]]
) -> Response:
    """Response of a request on the job, the job knowing a request is running until it's sent. Raises
    HTTPException(404) like _get_job(); a job an admin stopped answers it's cancelled, telling why."""
    try:
        job = _get_job(state, job_id, username)
    except JobStopped as e:
        answer = Job.json_response(JobStatus.CANCELLED, error_payload(e))
        return Response(content=answer.body, media_type="application/json")

    job.begin_request()
    try:
        answer = await build_answer(job)
    except BaseException:
        job.end_request()  # no response will be sent
        raise
    return _JobResponse(job, answer)


def _get_job(state: ServerState, job_id: str, username: str) -> Job:
    """Raises HTTPException(404) for an unknown job or a job of another user, JobStopped for one an admin stopped"""
    try:
        return state.resources.jobs.get(job_id, username)
    except JobNotFound as e:
        detail = "Unknown job: the server restarted, or the job was deleted or abandoned"
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail) from e


def _accepts_batch_encoding(accept_encoding: str) -> bool:
    """Whether an Accept-Encoding header announces BATCH_ENCODING. Its weights are ignored: the client never sets
    any, and httpx2 announces only the encodings it can decode."""
    codings = {item.split(";")[0].strip().lower() for item in accept_encoding.split(",")}
    return BATCH_ENCODING in codings


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_job(
    request: ExecuteRequest,
    http_request: Request,
    access_claims: dict = Depends(require_access_claims),
    state: ServerState = Depends(get_server_state),
    accept_encoding: Annotated[str, Header()] = "",
) -> _JobResponse:
    """Starts executing a query using infos sent by the client: a query_id, template hash (to check for staleness) and
    parameter values. Authorization is re-validated (query exists, is associated with server_id, user allowed).
    Answers at once with the job's id and its token, the only one the other routes of the job accept, see
    require_job_token(): the client needs no other token while the job runs.
    Its batches are compressed if the client announced BATCH_ENCODING."""

    username = access_claims["sub"]
    prepared = await prepare_execution(request, username, state)
    resources = state.resources

    log_entry = ExecutionLogEntry(
        server_id=request.server_id,
        user_id=username,
        user_display_name=prepared.user_ctx.user.display_name,
        query_id=request.query_id,
        start=datetime.now(UTC),
        parameters=request.display_parameters,
    )

    try:
        server = state.app_ctx.servers.servers_dict[request.server_id]
        job = resources.jobs.create(
            log_entry,
            state.batch_size,
            resources.execution_logs,
            resources.use_driver(server),
            prepared.template,
            prepared.params,
            prepared.semaphore,
            client_ip=client_host(http_request),
            compress=_accepts_batch_encoding(accept_encoding),
        )
    except BaseException:
        prepared.semaphore.release()  # the job didn't take it over
        raise

    log(f"Job {job.short_id} started for '{username}': '{request.query_id}' on '{request.server_id}'", logging.INFO)

    token = job_token(state, access_claims, job.id)  # before begin_request(): a failure would leave the request open
    job.begin_request()

    answer = job.json_response(JobStatus.RUNNING, extra={JobKey.JOB_ID: job.id, JobKey.JOB_TOKEN: token})
    return _JobResponse(job, answer, status_code=status.HTTP_201_CREATED)


@router.get("/{job_id}")
async def get_job_status(
    job_id: str,
    username: str = Depends(require_job_token),
    state: ServerState = Depends(get_server_state),
) -> Response:
    """Status of the job, once its execution is over or at most JOB_WAIT_SECS later"""
    return await _answer(state, job_id, username, lambda job: job.wait_status())


@router.get("/{job_id}/batches/{n}")
async def get_job_batch(
    job_id: str,
    n: Annotated[int, Path(ge=1)],
    username: str = Depends(require_job_token),
    state: ServerState = Depends(get_server_state),
) -> Response:
    """Batch `n` of the result, asking for it acknowledging batch n - 1, see Job.get_batch().
    409 if the execution isn't over, or if `n` is neither the last batch sent nor the next one."""
    try:
        return await _answer(state, job_id, username, lambda job: job.get_batch(n))
    except JobSequenceError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e


@router.delete("/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_job(
    job_id: str,
    username: str = Depends(require_job_token),
    state: ServerState = Depends(get_server_state),
) -> Response:
    """Stops the job, or acknowledges its last batch or its stop by an admin: what it holds is freed in the
    background"""
    try:
        job = _get_job(state, job_id, username)
    except JobStopped:
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    if job.status is JobStatus.RUNNING:
        log(f"Job {job.short_id} stopped by '{username}' while executing", logging.INFO)
    elif job.status is JobStatus.READY and not job.fully_read:
        sent = f"after batch {job.batches_sent}" if job.batches_sent else "before its first batch"
        log(f"Job {job.short_id} stopped by '{username}' while reading its result, {sent}", logging.INFO)

    state.resources.jobs.cancel(job_id, username)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
