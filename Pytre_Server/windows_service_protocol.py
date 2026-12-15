"""
What the server run as a Windows service (windows_service.py) shares with the calls to Windows
(windows_service_ctypes.py): the status told to the service control manager (SCM), and the interfaces of the calls,
which the tests fake on any platform.
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum
from typing import Protocol


class NotAServiceError(Exception):
    """The process wasn't started by the SCM, e.g. it was started from a console"""


class ServiceState(IntEnum):
    """States of a service told to the SCM (SERVICE_STATUS.dwCurrentState)"""

    STOPPED = 1
    START_PENDING = 2
    STOP_PENDING = 3
    RUNNING = 4


class ServiceExitCode(IntEnum):
    """Exit code of the service, told to the SCM with the stopped state and shown by `sc query`"""

    OK = 0
    NOT_STARTED = 1  # the server didn't start, e.g. no master password stored or its port is taken
    FAILED = 2  # the server stopped by itself, without any stop order


@dataclass(frozen=True)
class ServiceStatus:
    """Status of the service told to the SCM"""

    state: ServiceState
    accepts_stop: bool = False  # whether the SCM may send the STOP and SHUTDOWN controls
    exit_code: ServiceExitCode = ServiceExitCode.OK
    checkpoint: int = 0  # increased at each report of a pending state, to show the SCM it goes on
    wait_hint_ms: int = 0  # time the pending state may last before the next report


class ServiceManagerApi(Protocol):
    """Calls to the SCM, see windows_service_ctypes.WindowsServiceApi"""

    def run_dispatcher(self, service_main: Callable[[str], None]) -> None:
        """Hands the calling thread to the SCM, which calls `service_main` with the name of the service in a thread
        of its own. Returns once the service has reported its stopped state. Raises NotAServiceError if the process
        wasn't started by the SCM, OSError."""
        ...

    def register_handler(self, name: str, handler: Callable[[int], int]) -> int:
        """Handle to report the status of the service `name`, whose controls are then sent to `handler`. Raises
        OSError."""
        ...

    def set_status(self, handle: int, status: ServiceStatus) -> None:
        """Raises OSError"""
        ...


class EventLogApi(Protocol):
    """Calls to the Event Log, see windows_service_ctypes.WindowsEventLogApi"""

    def open(self, source: str) -> int:
        """Handle to write events of `source` to the Application log. Raises OSError."""
        ...

    def report(self, handle: int, level: int, event_id: int, message: str) -> None:
        """Writes an event, as an error, a warning or an information after the logging `level`. Raises OSError."""
        ...

    def close(self, handle: int) -> None: ...
