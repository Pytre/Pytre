"""
Admin webui routes for the jobs of the client API ("Running Jobs" page): the jobs in progress and those ended for
ENDED_KEEP_SECS, the slots of every SQL server, and the stop of a job by an admin. The page is kept up to date by a
stream of its state. Gated by require_admin_session (see admin_router.py).
"""

import asyncio
import json
import threading
from collections.abc import AsyncGenerator, Callable
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, StreamingResponse

from Pytre_Server.audit import audit
from Pytre_Server.jobs import ENDED_KEEP_SECS, JobNotFound
from Pytre_Server.routes.admin_auth import require_admin_session
from Pytre_Server.routes.admin_logs import DisconnectAware
from Pytre_Server.server_state import ServerState, client_host, get_server_state
from Pytre_Server.templating import templates

router = APIRouter(prefix="/jobs")

POLL_INTERVAL_SECS = 1


def _page_state(state: ServerState) -> dict[str, Any]:
    """What the page shows: the slots of every SQL server, the jobs in progress and those ended. Its dates rather
    than durations, so that it only changes when something happens to a job: the page counts the durations itself."""
    resources = state.resources
    usage = resources.servers_slot_usage(state.app_ctx.servers.servers_dict)
    return {
        "servers": [slots.to_dict() for slots in usage],
        "running": [view.to_dict() for view in resources.jobs.running()],
        "ended": [view.to_dict() for view in resources.jobs.ended()],
    }


@router.get("", response_class=HTMLResponse)
async def jobs_page(request: Request, state: ServerState = Depends(get_server_state)) -> HTMLResponse:
    """The page with its state at once, then kept up to date by jobs_stream(). `server_now` lets it count the
    durations even if the clock of the browser differs from the server's."""
    context = {
        "page_state": _page_state(state),
        "server_now": datetime.now(UTC).isoformat(),
        "ended_keep_mins": ENDED_KEEP_SECS // 60,
    }
    return templates.TemplateResponse(request, "admin/jobs.html", context)


async def _stream_events(
    page_state: Callable[[], str], stopping: threading.Event, http_request: DisconnectAware
) -> AsyncGenerator[str]:
    """SSE of the page's state: sent at once, then each time it changes, looked at every POLL_INTERVAL_SECS. Ends when
    the browser disconnects, or once `stopping` is set: the server would otherwise wait for its end before stopping.
    A connection cut by a proxy for want of traffic costs nothing: EventSource reconnects, and gets the state at once.

    A standalone function, like the one of the Server Logs page: the TestClient can't read a response that never
    ends."""
    sent = None
    while not stopping.is_set():
        if await http_request.is_disconnected():
            return

        current = page_state()
        if current != sent:
            yield f"data: {current}\n\n"
            sent = current

        await asyncio.sleep(POLL_INTERVAL_SECS)


@router.get("/stream")
async def jobs_stream(request: Request, state: ServerState = Depends(get_server_state)) -> StreamingResponse:
    return StreamingResponse(
        _stream_events(lambda: json.dumps(_page_state(state)), state.resources.stopping, request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/stop", status_code=status.HTTP_204_NO_CONTENT)
async def jobs_stop(
    request: Request,
    job_id: Annotated[str, Form()],
    state: ServerState = Depends(get_server_state),
    admin_username: str = Depends(require_admin_session),
) -> Response:
    """Stops a job in progress: removed at once and closed in the background, its client told so.
    404 for a job ended meanwhile.
    Asked by the page's script, which tells the outcome itself: the page stays up to date by jobs_stream()."""
    try:
        job = state.resources.jobs.stop(job_id)
    except JobNotFound as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job already ended") from e

    entry = job.log_entry
    msg = f"Job {job.short_id} of {job.username!r}, query {entry.query_id!r} on {entry.server_id!r}, "
    msg += f"stopped by admin {admin_username!r}"
    audit("job.stop", client_host(request), msg, actor=admin_username, target=job.username)

    return Response(status_code=status.HTTP_204_NO_CONTENT)
