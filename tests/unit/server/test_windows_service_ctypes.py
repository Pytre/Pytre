"""
Tests for Pytre_Server/windows_service_ctypes.py, Windows only: the real calls to the service control manager (SCM) and
the Event Log, from a process the SCM didn't start. What the service does with them is tested in
test_windows_service.py, with fake calls.
"""

import ctypes
import logging
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from Pytre_Server import windows_service
from Pytre_Server.windows_service import EventId, EventLog
from Pytre_Server.windows_service_protocol import ServiceExitCode, ServiceState, ServiceStatus

windows = pytest.importorskip("Pytre_Server.windows_service_ctypes", reason="Windows only", exc_type=ImportError)

pytestmark = pytest.mark.unit

TEST_SOURCE = "Pytre_Server_Tests"  # source of the events written by the tests, apart from the server's ones
PROJECT_ROOT = Path(__file__).resolve().parents[3]


def run_in_new_process(*args: str) -> subprocess.CompletedProcess:
    """Runs Python with `args` in a process of its own, from the root of the project: Windows lets a process call the
    dispatcher once, a second call failing with the error 1056 "service already running", even after a first one
    refused"""
    return subprocess.run(
        [sys.executable, *args], cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=60, check=False
    )


# ================================================================================
# Service control manager
# ================================================================================
def test_structures_have_the_size_windows_expects():
    pointer = ctypes.sizeof(ctypes.c_void_p)

    assert ctypes.sizeof(windows.SERVICE_STATUS) == 7 * 4
    assert ctypes.sizeof(windows.SERVICE_TABLE_ENTRYW) == 2 * pointer


def test_dispatcher_out_of_a_service_raises_not_a_service():
    """The main function is never called"""
    code = """
from Pytre_Server.windows_service_ctypes import WindowsServiceApi
from Pytre_Server.windows_service_protocol import NotAServiceError

called = []
try:
    WindowsServiceApi().run_dispatcher(called.append)
except NotAServiceError:
    print("NotAServiceError", called)
"""
    result = run_in_new_process("-c", code)

    assert result.stdout.strip() == "NotAServiceError []", result.stderr


def test_server_started_as_a_service_from_a_terminal_exits_with_a_message():
    """Before any master password or settings database is looked for"""
    result = run_in_new_process("-m", "Pytre_Server", "--service")

    assert result.returncode == 1, result.stderr
    assert "--service is only for the Windows service manager" in result.stderr


def test_handler_of_a_service_that_isnt_running_is_refused():
    """Only the process the SCM started for a service can register its handler"""
    with pytest.raises(OSError):
        windows.WindowsServiceApi().register_handler(TEST_SOURCE, lambda control: 0)


def test_status_with_an_invalid_handle_is_refused():
    status = ServiceStatus(ServiceState.STOPPED, exit_code=ServiceExitCode.NOT_STARTED)

    with pytest.raises(OSError):
        windows.WindowsServiceApi().set_status(0, status)


# ================================================================================
# Event Log
# ================================================================================
@pytest.mark.parametrize(
    ("level", "event_type"),
    [
        (logging.CRITICAL, windows.EVENTLOG_ERROR_TYPE),
        (logging.ERROR, windows.EVENTLOG_ERROR_TYPE),
        (logging.WARNING, windows.EVENTLOG_WARNING_TYPE),
        (logging.INFO, windows.EVENTLOG_INFORMATION_TYPE),
        (logging.DEBUG, windows.EVENTLOG_INFORMATION_TYPE),
    ],
)
def test_level_of_the_logs_gives_the_type_of_the_event(level, event_type):
    assert windows._event_type(level) == event_type


def last_event_xml(source: str, marker: str, timeout_secs: float = 10.0) -> str:
    """XML of the last event of `source` in the Application log holding `marker`, read with wevtutil"""
    query = f"*[System[Provider[@Name='{source}']]]"
    deadline = time.monotonic() + timeout_secs
    while True:
        output = subprocess.run(
            ["wevtutil", "qe", "Application", f"/q:{query}", "/c:5", "/rd:true", "/f:xml"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for event in output.split("</Event>"):
            if marker in event:
                return event
        if time.monotonic() > deadline:
            pytest.fail(f"No event of {source!r} holding {marker!r} in the Application log")
        time.sleep(0.2)


def test_event_written_is_in_the_application_log():
    """The source of the tests isn't declared: Windows writes the event all the same"""
    marker = f"test event {uuid.uuid4()}"
    api = windows.WindowsEventLogApi()
    handle = api.open(TEST_SOURCE)
    try:
        api.report(handle, logging.INFO, EventId.STARTED, f"Service started, {marker}")
    finally:
        api.close(handle)

    event = last_event_xml(TEST_SOURCE, marker)
    assert f">{int(EventId.STARTED)}</EventID>" in event
    assert "<Level>4</Level>" in event  # information
    assert f"<Data>Service started, {marker}</Data>" in event


def test_event_log_of_the_server_writes_with_the_real_calls(monkeypatch):
    """EventLog without fake calls uses the Windows ones. Written as the source of the tests, not the server's."""
    monkeypatch.setattr(windows_service, "EVENT_SOURCE", TEST_SOURCE)
    marker = f"test event {uuid.uuid4()}"
    event_log = EventLog()
    try:
        assert event_log.write(f"Server warning, {marker}", logging.WARNING, EventId.LOGGED)
    finally:
        event_log.close()

    event = last_event_xml(TEST_SOURCE, marker)
    assert "<Level>3</Level>" in event  # warning


def test_event_with_an_invalid_handle_is_refused():
    with pytest.raises(OSError):
        windows.WindowsEventLogApi().report(0, logging.INFO, EventId.STARTED, "Service started")
