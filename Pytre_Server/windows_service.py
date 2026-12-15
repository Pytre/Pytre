"""
The server as a Windows service (option --service). The service control manager (SCM) starts the process, which hands
it its main thread at once: the SCM expects it within 30 secs. The SCM then calls the main function of the service in
a thread of its own, where the server is prepared (master password, application) then run by uvicorn, which sets no
signal handlers out of the main thread. A stop order of the SCM asks uvicorn to exit, which then closes the
application as on Ctrl+C.

This module decides what to tell the SCM and when, and can be tested on any platform with a fake SCM: the calls to
Windows are in windows_service_ctypes.py, what both share in windows_service_protocol.py.
"""

import contextlib
import logging
import sys
import threading
from collections.abc import Callable
from enum import IntEnum
from typing import Any, Protocol

from Pytre_Core.utils import log as _log
from Pytre_Server.windows_service_protocol import (
    EventLogApi,
    ServiceExitCode,
    ServiceManagerApi,
    ServiceState,
    ServiceStatus,
)

EVENT_SOURCE: str = "Pytre_Server"  # source of the events written to the Application log of Windows
START_WAIT_HINT_SECS: float = 30.0  # time the SCM is told the start may take
STOP_WAIT_HINT_SECS: float = 30.0  # time the SCM is told the stop may take: requests in progress, then the jobs

NO_ERROR: int = 0  # answer of the control handler to a control it handled
ERROR_CALL_NOT_IMPLEMENTED: int = 120  # answer of the control handler to a control it ignores


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


# ------------------------------------------------------------------------------------------
# Imports depending on the platform
# ------------------------------------------------------------------------------------------
def _unsupported_api() -> Any:
    """Calls to Windows of another platform"""
    raise OSError(f"Windows services aren't supported on {sys.platform}")


if sys.platform == "win32":
    from Pytre_Server.windows_service_ctypes import (
        WindowsEventLogApi as PlatformEventLogApi,
        WindowsServiceApi as PlatformServiceApi,
    )
else:  # the module still imports, for its tests with fake calls: --service is refused out of Windows
    PlatformEventLogApi = PlatformServiceApi = _unsupported_api


# ------------------------------------------------------------------------------------------
# Event Log
# ------------------------------------------------------------------------------------------
class EventId(IntEnum):
    """Ids of the events written to the Application log"""

    STARTED = 1
    STOPPED = 2
    LOGGED = 3  # an error of the logs, see EventLogHandler


class EventLog:
    """The Application log of Windows, written as EVENT_SOURCE. Writing never raises: an event that can't be written
    is left out, the log file keeps the messages anyway."""

    MAX_MESSAGE_LEN: int = 31_000  # ReportEventW refuses a string over 31 839 characters

    def __init__(self, api: EventLogApi | None = None):
        self._api: EventLogApi = api if api is not None else PlatformEventLogApi()
        self._handle: int | None = None

        try:
            self._handle = self._api.open(EVENT_SOURCE)
        except OSError as e:
            log(f"Windows Event Log unavailable: {e}", logging.WARNING)

    def write(self, message: str, level: int, event_id: EventId) -> bool:
        """Writes `message` as an error, a warning or an information after the logging `level`: whether it was"""
        if self._handle is None:
            return False

        try:
            self._api.report(self._handle, level, event_id, message[: self.MAX_MESSAGE_LEN])
        except OSError:
            return False  # not logged: the log could send it back here
        return True

    def close(self) -> None:
        if self._handle is not None:
            self._api.close(self._handle)
            self._handle = None


class EventLogHandler(logging.Handler):
    """Writes the records of the logs to the Event Log, from `level`: the errors by default, the reasons why the
    server couldn't start included"""

    def __init__(self, event_log: EventLog, level: int = logging.ERROR):
        super().__init__(level)
        self._event_log: EventLog = event_log

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._event_log.write(self.format(record), record.levelno, EventId.LOGGED)
        except Exception:
            self.handleError(record)


# ------------------------------------------------------------------------------------------
# Service
# ------------------------------------------------------------------------------------------
class ServiceControl(IntEnum):
    """Controls of the SCM the service handles"""

    STOP = 1
    INTERROGATE = 4
    SHUTDOWN = 5  # the system is shutting down


class RunnableServer(Protocol):
    """What the service uses of uvicorn_server.UvicornServer"""

    started: bool
    should_exit: bool
    on_started: Callable[[], None] | None

    def run(self) -> None: ...


def run_as_service(
    prepare: Callable[[], RunnableServer | None], event_log: EventLog, api: ServiceManagerApi | None = None
) -> ServiceExitCode:
    """Runs the server `prepare` gives as a Windows service, until the SCM stops it: how it stopped. `prepare` makes
    the server ready to run (master password, application), or returns None if it can't, having logged why. Raises
    NotAServiceError if the process wasn't started by the SCM."""
    service_api: ServiceManagerApi = api if api is not None else PlatformServiceApi()
    service = _Service(service_api, prepare, event_log)
    service_api.run_dispatcher(service.main)
    return service.exit_code


class _Service:
    """A run of the service, from the main function called by the SCM to the stopped state"""

    def __init__(self, api: ServiceManagerApi, prepare: Callable[[], RunnableServer | None], event_log: EventLog):
        """`api` tells the SCM the states of the service, `prepare` gives the server ready to run or None if it can't,
        having logged why, and `event_log` gets the start and the stop of the service"""
        self._api: ServiceManagerApi = api
        self._prepare: Callable[[], RunnableServer | None] = prepare
        self._event_log: EventLog = event_log
        self._handle: int | None = None
        self._server: RunnableServer | None = None
        self._stop_requested = threading.Event()
        self._lock = threading.Lock()  # the main function, the control handler and the server all report states
        self._checkpoint: int = 0
        self._stopped: bool = False
        self.exit_code: ServiceExitCode = ServiceExitCode.NOT_STARTED

    def main(self, name: str) -> None:
        """Main function of the service, called by the SCM in a thread of its own. Never raises: the SCM would then
        wait for the stopped state forever."""
        try:
            self._handle = self._api.register_handler(name, self._on_control)
        except OSError as e:  # nothing can be told to the SCM then, which gives up on the start after its timeout
            log(f"Service {name!r} couldn't register its control handler: {e}", logging.ERROR)
            return

        self._report(ServiceState.START_PENDING, wait_hint_secs=START_WAIT_HINT_SECS)
        log(f"Service {name!r} starting")
        try:
            self.exit_code = self._run()
        except BaseException as e:  # SystemExit included: the SCM must get the stopped state whatever happens
            log(f"Service stopped by an unexpected error: {e!r}", logging.ERROR)
            started = self._server is not None and self._server.started
            self.exit_code = ServiceExitCode.FAILED if started else ServiceExitCode.NOT_STARTED

        self._report_stopped()

    def _run(self) -> ServiceExitCode:
        server = self._prepare()
        if server is None:
            return ServiceExitCode.NOT_STARTED  # the reason is logged

        self._server = server
        server.on_started = self._report_running
        # uvicorn calls sys.exit() when it can't start, e.g. its port is taken, having logged why
        with contextlib.suppress(SystemExit):
            server.run()

        if not server.started:
            return ServiceExitCode.NOT_STARTED
        return ServiceExitCode.OK if self._stop_requested.is_set() else ServiceExitCode.FAILED

    def _report_running(self) -> None:
        """Called by the server in its event loop once it serves"""
        if self._report(ServiceState.RUNNING):
            log("Service started")
            self._event_log.write("Service started", logging.INFO, EventId.STARTED)

    def _report_stopped(self) -> None:
        if self.exit_code is ServiceExitCode.OK:
            msg, level = "Service stopped", logging.INFO
        else:
            reason = "the server didn't start" if self.exit_code is ServiceExitCode.NOT_STARTED else "server failure"
            msg, level = f"Service stopped, exit code {int(self.exit_code)}: {reason}", logging.WARNING

        # the event before the state: the process may end as soon as the SCM knows the service stopped
        log(msg, level)  # a warning at most: the reason was logged as an error, the Event Log got it then
        self._event_log.write(msg, level, EventId.STOPPED)
        self._report(ServiceState.STOPPED, exit_code=self.exit_code)

    def _on_control(self, control: int) -> int:
        """Handler of the controls of the SCM, called in the thread given to the SCM. Never raises."""
        try:
            if control in (ServiceControl.STOP, ServiceControl.SHUTDOWN):
                log(f"Service stop requested ({ServiceControl(control).name})")
                self._stop_requested.set()
                self._report(ServiceState.STOP_PENDING, wait_hint_secs=STOP_WAIT_HINT_SECS)
                if self._server is not None:
                    self._server.should_exit = True
                return NO_ERROR
            if control == ServiceControl.INTERROGATE:
                return NO_ERROR
            return ERROR_CALL_NOT_IMPLEMENTED
        except Exception as e:
            log(f"Service control {control} failed: {e!r}", logging.ERROR)
            return NO_ERROR

    def _report(
        self, state: ServiceState, exit_code: ServiceExitCode = ServiceExitCode.OK, wait_hint_secs: float = 0.0
    ) -> bool:
        """Tells the SCM the state of the service: whether it was. Never after the stopped state, the handle is no
        longer valid then."""
        with self._lock:
            if self._stopped or self._handle is None:
                return False

            pending = state in (ServiceState.START_PENDING, ServiceState.STOP_PENDING)
            self._checkpoint = self._checkpoint + 1 if pending else 0
            status = ServiceStatus(
                state,
                accepts_stop=state not in (ServiceState.START_PENDING, ServiceState.STOPPED),
                exit_code=exit_code,
                checkpoint=self._checkpoint,
                wait_hint_ms=int(wait_hint_secs * 1000),
            )
            self._stopped = state is ServiceState.STOPPED
            try:
                self._api.set_status(self._handle, status)
            except OSError as e:
                log(f"Service state {state.name} not told to the service manager: {e}", logging.ERROR)
                return False

        return True
