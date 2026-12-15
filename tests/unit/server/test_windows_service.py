"""
Tests for Pytre_Server/windows_service.py: what the service tells the service control manager (SCM) and the Event Log,
with fake calls to Windows, on any platform. The real calls are tested in test_windows_service_ctypes.py.
"""

import logging
import sys
import threading
from collections.abc import Callable

import pytest

from Pytre_Server import windows_service
from Pytre_Server.windows_service import (
    ERROR_CALL_NOT_IMPLEMENTED,
    EVENT_SOURCE,
    NO_ERROR,
    EventId,
    EventLog,
    EventLogHandler,
    ServiceControl,
    run_as_service,
)
from Pytre_Server.windows_service_protocol import NotAServiceError, ServiceExitCode, ServiceState, ServiceStatus

pytestmark = pytest.mark.unit

SERVICE_NAME = "Pytre_Server"
SCM_HANDLE = 7
EVENT_LOG_HANDLE = 3


# ================================================================================
# Fakes
# ================================================================================
class FakeScm:
    """The SCM: calls the main function of the service, by default in the calling thread, and keeps what it's told"""

    def __init__(self, in_thread: bool = False, failing_states: tuple[ServiceState, ...] = ()):
        self.in_thread = in_thread
        self.failing_states = failing_states  # states set_status() refuses
        self.statuses: list[ServiceStatus] = []
        self.handler: Callable[[int], int] | None = None
        self.registered_name: str | None = None
        self.register_error: OSError | None = None
        self.dispatcher_error: Exception | None = None
        self.running = threading.Event()

    def run_dispatcher(self, service_main: Callable[[str], None]) -> None:
        if self.dispatcher_error is not None:
            raise self.dispatcher_error
        if not self.in_thread:
            service_main(SERVICE_NAME)
            return

        thread = threading.Thread(target=service_main, args=(SERVICE_NAME,))
        thread.start()
        thread.join(timeout=10)
        assert not thread.is_alive()

    def register_handler(self, name: str, handler: Callable[[int], int]) -> int:
        if self.register_error is not None:
            raise self.register_error
        self.registered_name = name
        self.handler = handler
        return SCM_HANDLE

    def set_status(self, handle: int, status: ServiceStatus) -> None:
        assert handle == SCM_HANDLE
        if status.state in self.failing_states:
            raise OSError("SetServiceStatus failed")
        self.statuses.append(status)
        if status.state is ServiceState.RUNNING:
            self.running.set()

    def send(self, control: int) -> int:
        assert self.handler is not None
        return self.handler(control)

    @property
    def states(self) -> list[ServiceState]:
        return [status.state for status in self.statuses]


class FakeEventLogApi:
    """The Event Log: keeps the events written"""

    def __init__(self, open_error: OSError | None = None, report_error: OSError | None = None):
        self.open_error = open_error
        self.report_error = report_error
        self.source: str | None = None
        self.events: list[tuple[int, int, str]] = []  # (level, event id, message)
        self.closed: list[int] = []

    def open(self, source: str) -> int:
        if self.open_error is not None:
            raise self.open_error
        self.source = source
        return EVENT_LOG_HANDLE

    def report(self, handle: int, level: int, event_id: int, message: str) -> None:
        assert handle == EVENT_LOG_HANDLE
        if self.report_error is not None:
            raise self.report_error
        self.events.append((level, event_id, message))

    def close(self, handle: int) -> None:
        self.closed.append(handle)

    @property
    def event_ids(self) -> list[int]:
        return [event_id for _level, event_id, _message in self.events]


class FakeServer:
    """The server uvicorn runs. `during_run` is called once it serves, if it starts: it may send a control to the
    service, as the SCM would. Without a stop asked by then, it stops by itself unless `wait_for_exit`."""

    def __init__(
        self,
        starts: bool = True,
        during_run: Callable[[], object] | None = None,
        error: BaseException | None = None,
        wait_for_exit: bool = False,
    ):
        self.starts = starts
        self.during_run = during_run
        self.error = error
        self.wait_for_exit = wait_for_exit
        self.started = False
        self.should_exit = False
        self.on_started: Callable[[], None] | None = None
        self.exited = threading.Event()

    def run(self) -> None:
        if not self.starts:
            raise SystemExit(3)  # as uvicorn when it can't start, e.g. its port is taken

        self.started = True
        if self.on_started is not None:
            self.on_started()
        if self.during_run is not None:
            self.during_run()
        if self.error is not None:
            raise self.error
        if self.wait_for_exit:
            while not self.should_exit:
                threading.Event().wait(0.01)
        self.exited.set()


def run_service(
    server: FakeServer | None, scm: FakeScm | None = None, events: FakeEventLogApi | None = None
) -> tuple[ServiceExitCode, FakeScm, FakeEventLogApi]:
    """Runs the service with `server` as what prepare() gives: its exit code, the SCM and the Event Log"""
    scm = scm if scm is not None else FakeScm()
    events = events if events is not None else FakeEventLogApi()
    exit_code = run_as_service(lambda: server, EventLog(events), scm)
    return exit_code, scm, events


@pytest.fixture
def scm() -> FakeScm:
    return FakeScm()


# ================================================================================
# States told to the SCM
# ================================================================================
def test_service_stopped_by_the_scm_reports_its_states_in_order(scm):
    server = FakeServer(during_run=lambda: scm.send(ServiceControl.STOP))

    exit_code, scm, events = run_service(server, scm)

    assert exit_code is ServiceExitCode.OK
    assert scm.registered_name == SERVICE_NAME
    assert scm.statuses == [
        ServiceStatus(ServiceState.START_PENDING, accepts_stop=False, checkpoint=1, wait_hint_ms=30_000),
        ServiceStatus(ServiceState.RUNNING, accepts_stop=True),
        ServiceStatus(ServiceState.STOP_PENDING, accepts_stop=True, checkpoint=1, wait_hint_ms=30_000),
        ServiceStatus(ServiceState.STOPPED, accepts_stop=False, exit_code=ServiceExitCode.OK),
    ]
    assert events.events == [
        (logging.INFO, EventId.STARTED, "Service started"),
        (logging.INFO, EventId.STOPPED, "Service stopped"),
    ]


def test_service_runs_in_the_thread_of_the_scm_until_stopped():
    """As on Windows: the main function runs in another thread than the dispatcher, the stop comes from a third one"""
    scm = FakeScm(in_thread=True)
    server = FakeServer(wait_for_exit=True)

    def stop_once_running() -> None:
        assert scm.running.wait(timeout=10)
        scm.send(ServiceControl.STOP)

    stopper = threading.Thread(target=stop_once_running)
    stopper.start()
    exit_code, scm, _events = run_service(server, scm)
    stopper.join(timeout=10)

    assert exit_code is ServiceExitCode.OK
    assert server.exited.is_set()
    assert scm.states == [
        ServiceState.START_PENDING,
        ServiceState.RUNNING,
        ServiceState.STOP_PENDING,
        ServiceState.STOPPED,
    ]


@pytest.mark.parametrize("control", [ServiceControl.STOP, ServiceControl.SHUTDOWN])
def test_stop_and_shutdown_ask_the_server_to_exit(scm, control):
    answers: list[int] = []
    server = FakeServer(during_run=lambda: answers.append(scm.send(control)))

    exit_code, scm, _events = run_service(server, scm)

    assert answers == [NO_ERROR]
    assert server.should_exit
    assert exit_code is ServiceExitCode.OK


def test_interrogate_is_answered_without_any_new_state(scm):
    answers: list[int] = []
    server = FakeServer(during_run=lambda: answers.append(scm.send(ServiceControl.INTERROGATE)))

    run_service(server, scm)

    assert answers == [NO_ERROR]
    assert scm.states == [ServiceState.START_PENDING, ServiceState.RUNNING, ServiceState.STOPPED]
    assert not server.should_exit


def test_control_the_service_doesnt_handle_is_refused(scm):
    answers: list[int] = []
    pause = 2  # SERVICE_CONTROL_PAUSE, never accepted
    server = FakeServer(during_run=lambda: answers.append(scm.send(pause)))

    run_service(server, scm)

    assert answers == [ERROR_CALL_NOT_IMPLEMENTED]
    assert not server.should_exit


def test_nothing_is_reported_after_the_stopped_state(scm):
    """The handle given by the SCM is no longer valid once it knows the service stopped"""
    server = FakeServer(during_run=lambda: scm.send(ServiceControl.STOP))
    run_service(server, scm)
    statuses = list(scm.statuses)

    assert scm.send(ServiceControl.STOP) == NO_ERROR
    assert scm.statuses == statuses


# ================================================================================
# Service that doesn't start or stops by itself
# ================================================================================
def test_server_that_cant_be_prepared_stops_the_service_as_not_started(scm, caplog):
    """prepare() returns None without a master password, having logged why"""
    with caplog.at_level(logging.INFO, logger="Pytre"):
        exit_code, scm, events = run_service(None, scm)

    assert exit_code is ServiceExitCode.NOT_STARTED
    assert scm.states == [ServiceState.START_PENDING, ServiceState.STOPPED]
    assert scm.statuses[-1].exit_code is ServiceExitCode.NOT_STARTED
    assert events.events == [
        (logging.WARNING, EventId.STOPPED, "Service stopped, exit code 1: the server didn't start"),
    ]
    assert "Service stopped, exit code 1: the server didn't start" in caplog.text


def test_server_that_cant_start_stops_the_service_as_not_started(scm):
    """uvicorn exits when its port is taken"""
    exit_code, scm, events = run_service(FakeServer(starts=False), scm)

    assert exit_code is ServiceExitCode.NOT_STARTED
    assert scm.states == [ServiceState.START_PENDING, ServiceState.STOPPED]
    assert scm.statuses[-1].exit_code is ServiceExitCode.NOT_STARTED
    assert events.event_ids == [EventId.STOPPED]


def test_server_stopping_by_itself_stops_the_service_as_failed(scm):
    exit_code, scm, events = run_service(FakeServer(), scm)

    assert exit_code is ServiceExitCode.FAILED
    assert scm.states == [ServiceState.START_PENDING, ServiceState.RUNNING, ServiceState.STOPPED]
    assert scm.statuses[-1].exit_code is ServiceExitCode.FAILED
    assert events.events[-1] == (logging.WARNING, EventId.STOPPED, "Service stopped, exit code 2: server failure")


def test_error_while_preparing_the_server_still_stops_the_service(scm, caplog):
    """The SCM would wait for the stopped state forever"""

    def prepare() -> FakeServer:
        raise RuntimeError("database locked")

    with caplog.at_level(logging.ERROR, logger="Pytre"):
        exit_code = run_as_service(prepare, EventLog(FakeEventLogApi()), scm)

    assert exit_code is ServiceExitCode.NOT_STARTED
    assert scm.states == [ServiceState.START_PENDING, ServiceState.STOPPED]
    assert "Service stopped by an unexpected error: RuntimeError('database locked')" in caplog.text


@pytest.mark.parametrize("error", [RuntimeError("boom"), SystemExit(1), KeyboardInterrupt()])
def test_error_of_the_running_server_stops_the_service_as_failed(scm, error):
    exit_code, scm, _events = run_service(FakeServer(error=error), scm)

    assert exit_code is ServiceExitCode.FAILED
    assert scm.states == [ServiceState.START_PENDING, ServiceState.RUNNING, ServiceState.STOPPED]


def test_service_whose_handler_cant_be_registered_neither_prepares_nor_reports(scm, caplog):
    """Without a handle nothing can be told to the SCM, which gives up on the start after its timeout"""
    scm.register_error = OSError("RegisterServiceCtrlHandlerExW failed")
    prepared: list[bool] = []

    def prepare() -> None:
        prepared.append(True)

    with caplog.at_level(logging.ERROR, logger="Pytre"):
        exit_code = run_as_service(prepare, EventLog(FakeEventLogApi()), scm)

    assert exit_code is ServiceExitCode.NOT_STARTED
    assert not prepared
    assert scm.statuses == []
    assert f"Service '{SERVICE_NAME}' couldn't register its control handler" in caplog.text


def test_state_the_scm_refuses_is_logged_and_the_service_goes_on(caplog):
    """The running state not told: no start event either, the service still stops when asked"""
    scm = FakeScm(failing_states=(ServiceState.RUNNING,))
    server = FakeServer(during_run=lambda: scm.send(ServiceControl.STOP))

    with caplog.at_level(logging.ERROR, logger="Pytre"):
        exit_code, scm, events = run_service(server, scm)

    assert exit_code is ServiceExitCode.OK
    assert scm.states == [ServiceState.START_PENDING, ServiceState.STOP_PENDING, ServiceState.STOPPED]
    assert events.event_ids == [EventId.STOPPED]
    assert "Service state RUNNING not told to the service manager: SetServiceStatus failed" in caplog.text


def test_process_not_started_by_the_scm_raises_not_a_service(scm):
    scm.dispatcher_error = NotAServiceError("not started by the SCM")

    with pytest.raises(NotAServiceError):
        run_service(FakeServer(), scm)

    assert scm.statuses == []


@pytest.mark.skipif(sys.platform == "win32", reason="the calls to Windows exist there")
def test_service_without_fake_calls_is_refused_out_of_windows():
    with pytest.raises(OSError, match="Windows services aren't supported"):
        run_as_service(FakeServer, EventLog(FakeEventLogApi()))


# ================================================================================
# Event Log
# ================================================================================
def test_event_log_writes_as_the_source_of_the_server():
    api = FakeEventLogApi()
    event_log = EventLog(api)

    assert event_log.write("Service started", logging.INFO, EventId.STARTED)

    assert api.source == EVENT_SOURCE
    assert api.events == [(logging.INFO, EventId.STARTED, "Service started")]


def test_event_log_cuts_a_message_too_long_for_windows():
    api = FakeEventLogApi()

    EventLog(api).write("x" * (EventLog.MAX_MESSAGE_LEN + 10), logging.ERROR, EventId.LOGGED)

    [(_level, _event_id, message)] = api.events
    assert len(message) == EventLog.MAX_MESSAGE_LEN


def test_event_log_that_cant_be_opened_is_left_out(caplog):
    with caplog.at_level(logging.WARNING, logger="Pytre"):
        event_log = EventLog(FakeEventLogApi(open_error=OSError("RegisterEventSourceW failed")))

    assert not event_log.write("Service started", logging.INFO, EventId.STARTED)
    event_log.close()
    assert "Windows Event Log unavailable: RegisterEventSourceW failed" in caplog.text


def test_event_that_cant_be_written_doesnt_raise():
    event_log = EventLog(FakeEventLogApi(report_error=OSError("ReportEventW failed")))

    assert not event_log.write("Service started", logging.INFO, EventId.STARTED)


def test_event_log_is_closed_once():
    api = FakeEventLogApi()
    event_log = EventLog(api)

    event_log.close()
    event_log.close()

    assert api.closed == [EVENT_LOG_HANDLE]
    assert not event_log.write("Service stopped", logging.INFO, EventId.STOPPED)


@pytest.mark.skipif(sys.platform == "win32", reason="the calls to Windows exist there")
def test_event_log_without_fake_calls_is_refused_out_of_windows():
    with pytest.raises(OSError, match="Windows services aren't supported"):
        EventLog()


def test_event_log_handler_writes_the_errors_only():
    api = FakeEventLogApi()
    logger = logging.getLogger("test_windows_service.handler")
    logger.propagate = False
    logger.setLevel(logging.INFO)
    handler = EventLogHandler(EventLog(api))
    handler.setFormatter(logging.Formatter("%(levelname)s - %(message)s"))
    logger.addHandler(handler)
    try:
        logger.info("Server started")
        logger.warning("Slow query")
        logger.error("Port 8000 already in use")
    finally:
        logger.removeHandler(handler)

    assert api.events == [(logging.ERROR, EventId.LOGGED, "ERROR - Port 8000 already in use")]


def test_event_log_handler_error_goes_to_handle_error(monkeypatch):
    """A failing handler must not break the logs"""
    handler = EventLogHandler(EventLog(FakeEventLogApi()))
    failures: list[logging.LogRecord] = []
    monkeypatch.setattr(handler, "format", lambda record: 1 / 0)
    monkeypatch.setattr(handler, "handleError", failures.append)
    record = logging.LogRecord("Pytre", logging.ERROR, __file__, 1, "boom", None, None)

    handler.emit(record)

    assert failures == [record]


# ================================================================================
# Platform
# ================================================================================
def test_platform_calls_are_chosen_once_for_the_platform():
    if sys.platform == "win32":
        assert windows_service.PlatformServiceApi.__name__ == "WindowsServiceApi"
        assert windows_service.PlatformEventLogApi.__name__ == "WindowsEventLogApi"
    else:
        assert windows_service.PlatformServiceApi is windows_service._unsupported_api
        assert windows_service.PlatformEventLogApi is windows_service._unsupported_api
