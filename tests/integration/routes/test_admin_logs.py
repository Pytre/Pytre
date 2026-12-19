"""
Integration tests for the /admin/logs routes (Pytre_Server/routes/admin_logs.py) - the live
application log viewer page, its SSE tail, and its "load older" endpoint.

The underlying LogBufferHandler is a process-wide singleton (see log_buffer.py's idempotent
setup_log_buffer()), shared across every test in the same pytest-xdist worker - entries logged by
other tests are expected to already be sitting in the buffer. Assertions here therefore always
check "my distinctively-tagged message is present somewhere", never "the buffer contains exactly
N entries" or "the buffer is empty".
"""

import logging
import uuid

import pytest

from Pytre_Core.utils import log as pytre_log
from Pytre_Server.log_buffer import SEPARATOR_MESSAGE
from Pytre_Server.routes import admin_logs

pytestmark = pytest.mark.integration


def _unique_marker() -> str:
    return f"test-marker-{uuid.uuid4()}"


def _buffered_messages(admin_client) -> list[str]:
    """Every message of the buffer, whatever its level"""
    return [e.message for e in admin_client.app.state.server.resources.log_buffer.entries_since(0)]


# ------------------------------------------------------------------------------------------
# Page
# ------------------------------------------------------------------------------------------
def test_logs_page_requires_admin_session(client):
    """No loopback/session -> redirected to login, same gate as every other /admin/* route."""
    response = client.get("/admin/logs", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/admin/login")


def test_logs_page_renders_level_checkboxes_and_pause_button(admin_client):
    response = admin_client.get("/admin/logs")

    assert response.status_code == 200
    for level in admin_logs.LEVELS:
        assert f'data-level="{level}"' in response.text
    assert 'id="logs-pause-btn"' in response.text


def test_logs_page_opens_with_the_default_levels_checked(admin_client):
    response = admin_client.get("/admin/logs")

    for level in admin_logs.LEVELS:
        checked = f'data-level="{level}" checked>' in response.text
        assert checked is (level in admin_logs.DEFAULT_LEVELS), level
    assert "DEBUG" not in admin_logs.DEFAULT_LEVELS


def test_logs_page_shows_only_the_entries_of_the_default_levels(admin_client):
    """A level unchecked is filtered by the server, not hidden in the page"""
    debug_marker, info_marker = _unique_marker(), _unique_marker()
    pytre_log(debug_marker, logging.DEBUG, sublogger="test_admin_logs")
    pytre_log(info_marker, sublogger="test_admin_logs")

    response = admin_client.get("/admin/logs")

    assert info_marker in response.text
    assert debug_marker not in response.text
    assert debug_marker in _buffered_messages(admin_client)  # it was logged: left out by the filter


def test_logs_page_shows_a_logged_message(admin_client):
    marker = _unique_marker()
    pytre_log(marker, sublogger="test_admin_logs")

    response = admin_client.get("/admin/logs")

    assert marker in response.text


def test_logs_page_caps_rendered_entries_at_initial_page_size(admin_client, monkeypatch):
    monkeypatch.setattr(admin_logs, "INITIAL_PAGE_SIZE", 2)
    markers = [_unique_marker() for _ in range(5)]
    for marker in markers:
        pytre_log(marker, sublogger="test_admin_logs")

    response = admin_client.get("/admin/logs")

    # only the 2 most recent of the 5 just-logged markers should appear - the rest (older, and
    # anything from other tests) are left out of the initial render on purpose
    assert markers[-1] in response.text
    assert markers[-2] in response.text
    assert markers[0] not in response.text


def test_logs_page_renders_stored_logs_below_a_separator_without_level(admin_client, tmp_path):
    marker = _unique_marker()
    log_file = tmp_path / "server.log"
    log_file.write_text(f"2026-10-31 10:13:20+0100 - INFO - Pytre.test - {marker}\n", encoding="utf-8")
    admin_client.app.state.server.resources.log_buffer.load_from_file(log_file)

    response = admin_client.get("/admin/logs")

    separator_pos = response.text.index('log-separator" data-seq="')
    assert SEPARATOR_MESSAGE in response.text
    assert separator_pos < response.text.index(marker)  # newest first: stored lines are under it
    separator_row = response.text[separator_pos : response.text.index("</div>", separator_pos)]
    assert "data-level" not in separator_row  # stays visible whatever the level filters


def test_sidebar_shows_logs_link(admin_client):
    response = admin_client.get("/admin/logs")

    assert 'href="/admin/logs">Server Logs<' in response.text


# ------------------------------------------------------------------------------------------
# Stream (SSE)
# ------------------------------------------------------------------------------------------
def test_logs_stream_requires_admin_session(client):
    response = client.get("/admin/logs/stream", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/admin/login")


### Everything past "did the request get past auth" - the stream's own generator logic
### (what it yields, when it stops) - is unit-tested directly in
### tests/unit/server/test_admin_logs.py against _stream_events(), not through a real HTTP
### round trip: Starlette's TestClient can't drive a StreamingResponse whose generator runs
### forever, since it waits for the response to finish before returning control to the test.


# ------------------------------------------------------------------------------------------
# Before (older-history pagination)
# ------------------------------------------------------------------------------------------
def test_logs_before_requires_admin_session(client):
    response = client.get("/admin/logs/before?before=1", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/admin/login")


def test_logs_before_returns_entries_preceding_the_given_seq(admin_client):
    log_buffer = admin_client.app.state.server.resources.log_buffer
    older_marker = _unique_marker()
    pytre_log(older_marker, sublogger="test_admin_logs")
    before_seq = max(e.seq for e in log_buffer.entries_since(0))
    newer_marker = _unique_marker()
    pytre_log(newer_marker, sublogger="test_admin_logs")

    response = admin_client.get(f"/admin/logs/before?before={before_seq + 1}&limit=5")

    assert response.status_code == 200
    messages = [e["message"] for e in response.json()]
    assert older_marker in messages
    assert newer_marker not in messages


def test_logs_before_flags_the_separator(admin_client, tmp_path):
    """The separator can be past the first page - buildRow() relies on this flag to render it."""
    log_file = tmp_path / "server.log"
    log_file.write_text(f"2026-10-31 10:13:20+0100 - INFO - Pytre.test - {_unique_marker()}\n", encoding="utf-8")
    log_buffer = admin_client.app.state.server.resources.log_buffer
    log_buffer.load_from_file(log_file)
    before_seq = max(e.seq for e in log_buffer.entries_since(0)) + 1

    response = admin_client.get(f"/admin/logs/before?before={before_seq}&limit=5")

    assert any(e["is_separator"] and e["message"] == SEPARATOR_MESSAGE for e in response.json())
    assert not all(e["is_separator"] for e in response.json())


def test_logs_before_is_empty_once_history_exhausted(admin_client):
    response = admin_client.get("/admin/logs/before?before=1&limit=5")

    assert response.status_code == 200
    assert response.json() == []


def _messages(response) -> list[str]:
    return [e["message"] for e in response.json()]


def test_logs_before_without_before_gives_the_latest_entries_of_the_levels_asked(admin_client):
    """As the page shows other levels: the latest warnings, even behind many more recent information messages"""
    warning_marker = _unique_marker()
    pytre_log(warning_marker, logging.WARNING, sublogger="test_admin_logs")
    for _ in range(5):
        pytre_log(_unique_marker(), sublogger="test_admin_logs")

    response = admin_client.get("/admin/logs/before?limit=3&levels=WARNING&levels=CRITICAL")

    assert response.status_code == 200
    assert warning_marker in _messages(response)
    assert {e["level_name"] for e in response.json() if not e["is_separator"]} <= {"WARNING", "CRITICAL"}


def test_logs_before_counts_only_the_entries_of_the_levels_asked(admin_client):
    """The infinite scroll goes on finding the warnings older than many information messages"""
    log_buffer = admin_client.app.state.server.resources.log_buffer
    warning_marker = _unique_marker()
    pytre_log(warning_marker, logging.WARNING, sublogger="test_admin_logs")
    for _ in range(5):
        pytre_log(_unique_marker(), sublogger="test_admin_logs")
    before_seq = max(e.seq for e in log_buffer.entries_since(0)) + 1

    response = admin_client.get(f"/admin/logs/before?before={before_seq}&limit=1&levels=WARNING")

    assert _messages(response) == [warning_marker]


def test_logs_before_without_levels_leaves_debug_out(admin_client):
    debug_marker, info_marker = _unique_marker(), _unique_marker()
    pytre_log(debug_marker, logging.DEBUG, sublogger="test_admin_logs")
    pytre_log(info_marker, sublogger="test_admin_logs")

    messages = _messages(admin_client.get("/admin/logs/before?limit=50"))

    assert info_marker in messages
    assert debug_marker not in messages
    assert debug_marker in _buffered_messages(admin_client)


def test_logs_before_with_every_level_unchecked_gives_only_the_separator(admin_client, tmp_path):
    log_file = tmp_path / "server.log"
    log_file.write_text(f"2026-10-31 10:13:20+0100 - INFO - Pytre.test - {_unique_marker()}\n", encoding="utf-8")
    admin_client.app.state.server.resources.log_buffer.load_from_file(log_file)
    pytre_log(_unique_marker(), sublogger="test_admin_logs")

    entries = admin_client.get("/admin/logs/before?limit=50&levels=").json()

    assert entries
    assert all(e["is_separator"] for e in entries)
