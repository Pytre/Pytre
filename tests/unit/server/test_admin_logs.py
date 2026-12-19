"""
Tests for Pytre_Server/routes/admin_logs.py's _stream_events() - the SSE tail generator.

Tested directly rather than through a real HTTP round trip: Starlette's TestClient can't drive a
StreamingResponse whose generator runs forever (it waits for the response to finish before
returning control to the test) - see tests/integration/routes/test_admin_logs.py for the
HTTP-level tests (page rendering, auth gating, /before pagination) that don't have this problem.
"""

import json
import logging
import threading
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import Request

from Pytre_Server.log_buffer import LogBufferHandler
from Pytre_Server.routes import admin_logs
from Pytre_Server.server_state import ServerState


@pytest.fixture
def anyio_backend():
    return "asyncio"


class _FakeDisconnectRequest:
    """Simulates FastAPI's Request.is_disconnected() - stays connected by default,
    or disconnects after a given number of calls."""

    def __init__(self, disconnect_after: int | None = None):
        self.calls = 0
        self._disconnect_after = disconnect_after

    async def is_disconnected(self) -> bool:
        self.calls += 1
        if self._disconnect_after is None:
            return False
        return self.calls > self._disconnect_after


def _make_record(msg: str, level: int = logging.INFO) -> logging.LogRecord:
    return logging.LogRecord(
        name="Pytre.test", level=level, pathname=__file__, lineno=1, msg=msg, args=None, exc_info=None
    )


def _parse_event(chunk: str) -> dict:
    """Parses one SSE event (`id: <seq>` then `data: <json>`) and checks that its id is the entry's
    own seq - what the browser sends back as Last-Event-ID when EventSource reconnects."""
    assert chunk.endswith("\n\n")
    id_line, data_line = chunk[:-2].split("\n")
    assert id_line.startswith("id: ") and data_line.startswith("data: ")
    entry = json.loads(data_line[len("data: ") :])
    assert int(id_line[len("id: ") :]) == entry["seq"]
    return entry


async def _collect(gen) -> list[dict]:
    return [_parse_event(chunk) async for chunk in gen]


def _fake_state(log_buffer: LogBufferHandler) -> ServerState:
    return cast(
        ServerState, SimpleNamespace(resources=SimpleNamespace(log_buffer=log_buffer, stopping=threading.Event()))
    )


@pytest.mark.unit
@pytest.mark.anyio
async def test_stream_events_yields_entries_strictly_after_the_given_seq(monkeypatch):
    monkeypatch.setattr(admin_logs, "POLL_INTERVAL_SECS", 0.01)
    log_buffer = LogBufferHandler(max_bytes=10_000)
    log_buffer.emit(_make_record("before"))
    after = log_buffer.entries_since(0)[0].seq
    log_buffer.emit(_make_record("after-1"))
    log_buffer.emit(_make_record("after-2"))

    events = await _collect(
        admin_logs._stream_events(log_buffer, threading.Event(), _FakeDisconnectRequest(disconnect_after=1), after)
    )

    assert [e["message"] for e in events] == ["after-1", "after-2"]


@pytest.mark.unit
@pytest.mark.anyio
async def test_stream_events_stops_once_client_disconnects():
    """A single poll cycle happens (disconnect_after=1) before the stop is noticed - must not
    keep polling forever past that point."""
    log_buffer = LogBufferHandler(max_bytes=10_000)
    request = _FakeDisconnectRequest(disconnect_after=1)

    events = await _collect(admin_logs._stream_events(log_buffer, threading.Event(), request, after=0))

    assert events == []
    assert request.calls == 2  # one "not yet" check, one "now disconnected" check


@pytest.mark.unit
@pytest.mark.anyio
async def test_stream_events_ends_once_the_server_stops_having_sent_the_start_of_the_stop(monkeypatch):
    """Still connected: the server would wait for the end of the stream before stopping. The stop starts while an
    entry is being sent, as uvicorn does: the event set, then its message logged at once"""
    monkeypatch.setattr(admin_logs, "POLL_INTERVAL_SECS", 0.01)
    log_buffer = LogBufferHandler(max_bytes=10_000)
    log_buffer.emit(_make_record("before the stop"))
    stopping = threading.Event()
    stream = admin_logs._stream_events(log_buffer, stopping, _FakeDisconnectRequest(), after=0)

    first = _parse_event(await anext(stream))  # the stream waits there for the entry to be sent
    log_buffer.emit(_make_record("Service stop requested"))
    stopping.set()
    log_buffer.emit(_make_record("Shutting down"))

    assert first["message"] == "before the stop"
    assert [e["message"] for e in await _collect(stream)] == ["Service stop requested", "Shutting down"]


@pytest.mark.unit
@pytest.mark.anyio
async def test_stream_events_sends_what_is_logged_then_ends_once_the_server_stopped():
    log_buffer = LogBufferHandler(max_bytes=10_000)
    log_buffer.emit(_make_record("logged before"))
    stopping = threading.Event()
    stopping.set()
    request = _FakeDisconnectRequest()

    events = await _collect(admin_logs._stream_events(log_buffer, stopping, request, after=0))

    assert [e["message"] for e in events] == ["logged before"]
    assert request.calls == 1  # a single round


@pytest.mark.unit
@pytest.mark.anyio
async def test_stream_events_sends_only_the_entries_of_the_levels_shown(monkeypatch):
    monkeypatch.setattr(admin_logs, "POLL_INTERVAL_SECS", 0.01)
    log_buffer = LogBufferHandler(max_bytes=10_000)
    log_buffer.emit(_make_record("info"))
    log_buffer.emit(_make_record("warning", level=logging.WARNING))
    log_buffer.emit(_make_record("debug", level=logging.DEBUG))

    stream = admin_logs._stream_events(
        log_buffer, threading.Event(), _FakeDisconnectRequest(disconnect_after=1), after=0, levels=["WARNING"]
    )

    assert [e["message"] for e in await _collect(stream)] == ["warning"]


@pytest.mark.unit
@pytest.mark.anyio
async def test_logs_stream_shows_the_default_levels_without_any_asked(monkeypatch):
    """DEBUG left out, as in the page when it opens"""
    monkeypatch.setattr(admin_logs, "POLL_INTERVAL_SECS", 0.01)
    log_buffer = LogBufferHandler(max_bytes=10_000)
    log_buffer.emit(_make_record("debug", level=logging.DEBUG))
    log_buffer.emit(_make_record("info"))
    request = cast(Request, _FakeDisconnectRequest(disconnect_after=1))

    response = await admin_logs.logs_stream(request, after=0, last_event_id=None, state=_fake_state(log_buffer))

    assert [e["message"] for e in await _collect(response.body_iterator)] == ["info"]


@pytest.mark.unit
@pytest.mark.anyio
async def test_stream_events_stops_immediately_if_already_disconnected():
    log_buffer = LogBufferHandler(max_bytes=10_000)
    log_buffer.emit(_make_record("never sent"))

    events = await _collect(
        admin_logs._stream_events(log_buffer, threading.Event(), _FakeDisconnectRequest(disconnect_after=0), after=0)
    )

    assert events == []


@pytest.mark.unit
@pytest.mark.anyio
async def test_stream_events_yields_nothing_when_log_buffer_is_none():
    events = await _collect(
        admin_logs._stream_events(None, threading.Event(), _FakeDisconnectRequest(disconnect_after=0), after=0)
    )

    assert events == []


@pytest.mark.unit
@pytest.mark.anyio
async def test_stream_events_advances_cursor_so_each_entry_is_sent_only_once(monkeypatch):
    """Entries already seen on an earlier poll must not be resent on a later one."""
    monkeypatch.setattr(admin_logs, "POLL_INTERVAL_SECS", 0.01)
    log_buffer = LogBufferHandler(max_bytes=10_000)
    log_buffer.emit(_make_record("one"))

    events = await _collect(
        admin_logs._stream_events(log_buffer, threading.Event(), _FakeDisconnectRequest(disconnect_after=2), after=0)
    )

    assert [e["message"] for e in events] == ["one"]


@pytest.mark.unit
@pytest.mark.anyio
async def test_logs_stream_resumes_from_last_event_id_on_reconnect(monkeypatch):
    """Regression: an EventSource reconnect requests the page's original URL (`?after=` from page
    load) again - resuming from `after` replayed every entry already shown since then. The
    Last-Event-ID header it sends along must take precedence."""
    monkeypatch.setattr(admin_logs, "POLL_INTERVAL_SECS", 0.01)
    log_buffer = LogBufferHandler(max_bytes=10_000)
    log_buffer.emit(_make_record("already-shown"))
    last_event_id = log_buffer.entries_since(0)[0].seq
    log_buffer.emit(_make_record("new"))
    request = cast(Request, _FakeDisconnectRequest(disconnect_after=1))

    response = await admin_logs.logs_stream(
        request, after=0, last_event_id=last_event_id, state=_fake_state(log_buffer)
    )
    events = await _collect(response.body_iterator)

    assert [e["message"] for e in events] == ["new"]


@pytest.mark.unit
@pytest.mark.anyio
async def test_logs_stream_starts_from_after_without_last_event_id(monkeypatch):
    """First connection of the page: no Last-Event-ID yet, `after` is the starting point."""
    monkeypatch.setattr(admin_logs, "POLL_INTERVAL_SECS", 0.01)
    log_buffer = LogBufferHandler(max_bytes=10_000)
    log_buffer.emit(_make_record("rendered-with-page"))
    after = log_buffer.entries_since(0)[0].seq
    log_buffer.emit(_make_record("new"))
    request = cast(Request, _FakeDisconnectRequest(disconnect_after=1))

    response = await admin_logs.logs_stream(request, after=after, last_event_id=None, state=_fake_state(log_buffer))
    events = await _collect(response.body_iterator)

    assert [e["message"] for e in events] == ["new"]
