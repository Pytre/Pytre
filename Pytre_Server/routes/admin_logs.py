"""
Admin webui routes for the live application log viewer ("Logs" page) - a read-only tail of what
the process-wide logger has captured in its LogBufferHandler since this process started.
Gated by require_admin_session (see admin_router.py).
"""

import asyncio
import threading
from collections.abc import AsyncGenerator, Collection
from typing import Annotated, Protocol

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from Pytre_Server.log_buffer import LogBufferHandler
from Pytre_Server.server_state import ServerState, get_server_state
from Pytre_Server.templating import templates

router = APIRouter(prefix="/logs")

POLL_INTERVAL_SECS = 0.75
INITIAL_PAGE_SIZE = 300
BATCH_SIZE = 300
LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
DEFAULT_LEVELS = tuple(level for level in LEVELS if level != "DEBUG")  # shown when the page opens


class DisconnectAware(Protocol):
    """Minimal surface needed from FastAPI's Request - only is_disconnected() - lets tests pass lightweight doubles
    instead of a full ASGI Request"""

    async def is_disconnected(self) -> bool: ...


@router.get("", response_class=HTMLResponse)
def logs_page(request: Request, state: ServerState = Depends(get_server_state)) -> HTMLResponse:
    """Renders the most recent INITIAL_PAGE_SIZE entries of DEFAULT_LEVELS, newest first - never the whole buffer,
    which can hold many more than that (bounded by bytes, not entry count - see log_buffer.py). The page asks for
    other levels itself, see logs_before()."""
    log_buffer = state.resources.log_buffer
    entries = log_buffer.entries_latest(INITIAL_PAGE_SIZE, DEFAULT_LEVELS) if log_buffer is not None else []

    context = {
        "entries": entries,
        "last_seq": entries[0].seq if entries else 0,
        "levels": LEVELS,
        "default_levels": DEFAULT_LEVELS,
    }
    return templates.TemplateResponse(request, "admin/logs.html", context)


async def _stream_events(
    log_buffer: LogBufferHandler | None,
    stopping: threading.Event,
    http_request: DisconnectAware,
    after: int,
    levels: Collection[str] | None = None,
) -> AsyncGenerator[str]:
    """SSE tail of new entries of `levels`, all levels if None, past `after`. Oldest first. The client prepends
    each one in turn, which naturally keeps the newest-on-top order correct with no client-side sorting needed.
    Each event carries its seq as SSE `id`, sent back by the browser as Last-Event-ID when EventSource reconnects
    on its own - see logs_stream().

    Ends when the browser disconnects, or once `stopping` is set, having sent the entries logged until then, the
    start of the stop included: the server would otherwise wait for its end before stopping, see UvicornServer.

    A standalone function (not nested in the route) so it can be unit-tested directly with a fake
    DisconnectAware - Starlette's TestClient can't drive an HTTP request against a StreamingResponse
    whose generator runs forever (it waits for the response to finish before yielding control back
    to the test), so this can't be exercised through a real HTTP round trip in tests."""
    last_seq = after
    while True:
        stopping_now = stopping.is_set()  # checked before reading the entries: those logged until then are all sent

        if await http_request.is_disconnected():
            return

        if log_buffer is not None:
            for entry in log_buffer.entries_since(last_seq, levels):
                yield f"id: {entry.seq}\ndata: {entry.to_json()}\n\n"
                last_seq = entry.seq

        if stopping_now:
            return

        await asyncio.sleep(POLL_INTERVAL_SECS)


@router.get("/stream")
async def logs_stream(
    request: Request,
    after: int = 0,
    levels: Annotated[list[str] | None, Query()] = None,
    last_event_id: int | None = Header(None),
    state: ServerState = Depends(get_server_state),
) -> StreamingResponse:
    """`levels`: names of the levels shown, DEFAULT_LEVELS if not given. `after` is only the starting point of the
    page's first connection. On an automatic reconnect, EventSource requests that same URL again but sends the last
    received seq as Last-Event-ID - resuming from `after` instead would replay every entry already shown since the
    page loaded."""
    start = last_event_id if last_event_id is not None else after
    resources = state.resources
    shown_levels = levels if levels is not None else DEFAULT_LEVELS
    return StreamingResponse(
        _stream_events(resources.log_buffer, resources.stopping, request, start, shown_levels),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/before")
def logs_before(
    before: int | None = None,
    limit: int = BATCH_SIZE,
    levels: Annotated[list[str] | None, Query()] = None,
    state: ServerState = Depends(get_server_state),
) -> JSONResponse:
    """Entries of `levels`, DEFAULT_LEVELS if not given, newest first: the latest ones without `before`, as the page
    shows other levels, otherwise those just before `before` for its infinite scroll, ready to append at the bottom.
    Empty once there's nothing older left."""
    log_buffer = state.resources.log_buffer
    shown_levels = levels if levels is not None else DEFAULT_LEVELS

    if log_buffer is None:
        entries = []
    elif before is None:
        entries = log_buffer.entries_latest(limit, shown_levels)
    else:
        entries = log_buffer.entries_before(before, limit, shown_levels)

    return JSONResponse([e.to_dict() for e in entries])
