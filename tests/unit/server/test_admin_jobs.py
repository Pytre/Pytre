"""
Tests for Pytre_Server/routes/admin_jobs.py: the state of the Running Jobs page and its SSE stream.

The stream is tested directly rather than through a real HTTP round trip: Starlette's TestClient can't read a
StreamingResponse that never ends - see tests/integration/routes/test_admin_jobs.py for the HTTP-level tests.
"""

import json
import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast

import pytest

from Pytre_Server.jobs import JobEnd, JobView
from Pytre_Server.routes import admin_jobs
from Pytre_Server.server_state import ServerSlots, ServerState


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def no_poll_wait(monkeypatch):
    monkeypatch.setattr(admin_jobs, "POLL_INTERVAL_SECS", 0)


class _FakeDisconnectRequest:
    """Simulates Request.is_disconnected(): connected for `connected_calls` calls, then disconnected"""

    def __init__(self, connected_calls: int):
        self.calls = 0
        self._connected_calls = connected_calls

    async def is_disconnected(self) -> bool:
        self.calls += 1
        return self.calls > self._connected_calls


def _view(job_id: str, end: JobEnd | None = None) -> JobView:
    now = datetime.now(UTC)
    return JobView(
        id=job_id,
        username="u1",
        user_display_name="User One",
        client_ip="10.0.0.1",
        query_id="Q1",
        server_id="SRV1",
        parameters={"@p": "1"},
        started_at=now,
        executed_at=None,
        last_response_at=now,
        client_waiting=False,
        nb_rows=0,
        status=None,
        fully_read=False,
        end=end,
        ended_at=now if end else None,
        error=None,
    )


def _fake_state(slots: list[ServerSlots], running: list[JobView], ended: list[JobView]) -> tuple[ServerState, list]:
    """A state with those slots and jobs. Returns it with the list of the servers its slots were asked for."""
    asked: list = []

    def servers_slot_usage(servers):
        asked.append(servers)
        return slots

    resources = SimpleNamespace(
        servers_slot_usage=servers_slot_usage,
        jobs=SimpleNamespace(running=lambda: running, ended=lambda: ended),
    )
    app_ctx = SimpleNamespace(servers=SimpleNamespace(servers_dict={"SRV1": "server 1", "SRV2": "server 2"}))
    return cast(ServerState, SimpleNamespace(resources=resources, app_ctx=app_ctx)), asked


async def _collect(stream) -> list[str]:
    return [event async for event in stream]


# ------------------------------------------------------------------------------
# State of the page
# ------------------------------------------------------------------------------


@pytest.mark.unit
def test_the_page_state_shows_the_slots_of_every_server_in_their_order():
    """Busy or idle, the removed ones still in use among them: the page filters the jobs by server"""
    usage = [ServerSlots("SRV1", 30, 2, 0), ServerSlots("SRV2", 30, 0, 0), ServerSlots("SRV3", 1, 1, 0, removed=True)]
    state, asked = _fake_state(usage, [], [])

    page_state = admin_jobs._page_state(state)

    assert page_state["servers"] == [slots.to_dict() for slots in usage]
    assert asked == [{"SRV1": "server 1", "SRV2": "server 2"}]  # the configured servers, for their capacity


@pytest.mark.unit
def test_the_page_state_lists_the_running_and_ended_jobs_in_their_order():
    running, ended = [_view("r1"), _view("r2")], [_view("e2", JobEnd.READ), _view("e1", JobEnd.STOPPED)]
    state, _asked = _fake_state([], running, ended)

    page_state = admin_jobs._page_state(state)

    assert page_state["running"] == [view.to_dict() for view in running]
    assert page_state["ended"] == [view.to_dict() for view in ended]
    assert json.loads(json.dumps(page_state)) == page_state


# ------------------------------------------------------------------------------
# Stream
# ------------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.anyio
async def test_the_stream_sends_the_state_at_once_then_each_time_it_changes():
    states = iter(["a", "a", "b", "b", "a"])

    events = await _collect(
        admin_jobs._stream_events(lambda: next(states), threading.Event(), _FakeDisconnectRequest(5))
    )

    assert events == ["data: a\n\n", "data: b\n\n", "data: a\n\n"]


@pytest.mark.unit
@pytest.mark.anyio
async def test_the_stream_ends_once_the_browser_disconnects():
    request = _FakeDisconnectRequest(connected_calls=2)

    events = await _collect(admin_jobs._stream_events(lambda: str(request.calls), threading.Event(), request))

    assert events == ["data: 1\n\n", "data: 2\n\n"]


@pytest.mark.unit
@pytest.mark.anyio
async def test_the_stream_ends_once_the_server_stops():
    """The server would otherwise wait for the browser to leave before stopping"""
    stopping = threading.Event()

    def page_state() -> str:
        stopping.set()  # the server stops right after the first state
        return "a"

    events = await _collect(admin_jobs._stream_events(page_state, stopping, _FakeDisconnectRequest(100)))

    assert events == ["data: a\n\n"]


@pytest.mark.unit
@pytest.mark.anyio
async def test_the_stream_sends_nothing_once_the_server_is_stopping():
    stopping = threading.Event()
    stopping.set()

    assert await _collect(admin_jobs._stream_events(lambda: "a", stopping, _FakeDisconnectRequest(100))) == []
