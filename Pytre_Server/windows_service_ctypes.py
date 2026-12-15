"""
Calls to Windows of the server run as a service (see windows_service.py), through ctypes: the service control manager
and the Event Log, both in advapi32.
"""

import ctypes
import logging
import sys
from collections.abc import Callable
from ctypes import POINTER
from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR, LPVOID, LPWSTR, WORD

from Pytre_Server.windows_service_protocol import NotAServiceError, ServiceStatus

if sys.platform != "win32":
    raise ImportError("Windows only")

advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

# service control manager
SERVICE_WIN32_OWN_PROCESS = 0x10
SERVICE_ACCEPT_STOP = 0x1
SERVICE_ACCEPT_SHUTDOWN = 0x4

# errors
NO_ERROR = 0
ERROR_FAILED_SERVICE_CONTROLLER_CONNECT = 1063  # StartServiceCtrlDispatcherW out of a service
ERROR_SERVICE_SPECIFIC_ERROR = 1066  # exit code of a service stopped with an exit code of its own

# Event Log
EVENTLOG_ERROR_TYPE = 0x1
EVENTLOG_WARNING_TYPE = 0x2
EVENTLOG_INFORMATION_TYPE = 0x4


class SERVICE_STATUS(ctypes.Structure):
    _fields_ = [
        ("dwServiceType", DWORD),
        ("dwCurrentState", DWORD),
        ("dwControlsAccepted", DWORD),
        ("dwWin32ExitCode", DWORD),
        ("dwServiceSpecificExitCode", DWORD),
        ("dwCheckPoint", DWORD),
        ("dwWaitHint", DWORD),
    ]


# functions Windows calls back: the main function of the service and its control handler
SERVICE_MAIN_FUNCTION = ctypes.WINFUNCTYPE(None, DWORD, POINTER(LPWSTR))
HANDLER_FUNCTION_EX = ctypes.WINFUNCTYPE(DWORD, DWORD, DWORD, LPVOID, LPVOID)


class SERVICE_TABLE_ENTRYW(ctypes.Structure):
    _fields_ = [
        ("lpServiceName", LPWSTR),
        ("lpServiceProc", SERVICE_MAIN_FUNCTION),
    ]


def _declare(dll: ctypes.WinDLL, name: str, restype, *argtypes) -> None:
    function = getattr(dll, name)
    function.restype, function.argtypes = restype, list(argtypes)


# the Windows functions used, with their return type then their arguments
# fmt: off
_declare(advapi32, "StartServiceCtrlDispatcherW", BOOL, POINTER(SERVICE_TABLE_ENTRYW))
_declare(advapi32, "RegisterServiceCtrlHandlerExW", HANDLE, LPCWSTR, HANDLER_FUNCTION_EX, LPVOID)
_declare(advapi32, "SetServiceStatus", BOOL, HANDLE, POINTER(SERVICE_STATUS))
_declare(advapi32, "RegisterEventSourceW", HANDLE, LPCWSTR, LPCWSTR)
_declare(advapi32, "ReportEventW", BOOL, HANDLE, WORD, WORD, DWORD, LPVOID, WORD, DWORD, POINTER(LPCWSTR), LPVOID)
_declare(advapi32, "DeregisterEventSource", BOOL, HANDLE)
# fmt: on


class WindowsServiceApi:
    """The service control manager, see windows_service_protocol.ServiceManagerApi"""

    def __init__(self):
        self._callbacks: list = []  # the functions given to Windows, kept while it may call them

    def run_dispatcher(self, service_main: Callable[[str], None]) -> None:
        def main(argc: int, argv) -> None:
            service_main((argv[0] if argc else None) or "")

        main_function = SERVICE_MAIN_FUNCTION(main)
        self._callbacks.append(main_function)

        # the service of an own process: its name is ignored but can't be NULL; the table ends with an empty entry
        table = (SERVICE_TABLE_ENTRYW * 2)(SERVICE_TABLE_ENTRYW("", main_function))
        if not advapi32.StartServiceCtrlDispatcherW(table):
            error = ctypes.get_last_error()
            if error == ERROR_FAILED_SERVICE_CONTROLLER_CONNECT:
                raise NotAServiceError("Not started by the service control manager")
            raise ctypes.WinError(error)

    def register_handler(self, name: str, handler: Callable[[int], int]) -> int:
        def on_control(control: int, _event_type: int, _event_data: int | None, _context: int | None) -> int:
            return handler(control)

        handler_function = HANDLER_FUNCTION_EX(on_control)
        self._callbacks.append(handler_function)

        handle = advapi32.RegisterServiceCtrlHandlerExW(name, handler_function, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())

        return handle

    def set_status(self, handle: int, status: ServiceStatus) -> None:
        service_status = SERVICE_STATUS(
            SERVICE_WIN32_OWN_PROCESS,
            status.state,
            SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN if status.accepts_stop else 0,
            ERROR_SERVICE_SPECIFIC_ERROR if status.exit_code else NO_ERROR,
            status.exit_code,
            status.checkpoint,
            status.wait_hint_ms,
        )
        if not advapi32.SetServiceStatus(handle, ctypes.byref(service_status)):
            raise ctypes.WinError(ctypes.get_last_error())


class WindowsEventLogApi:
    """The Application log, see windows_service_protocol.EventLogApi"""

    def open(self, source: str) -> int:
        handle = advapi32.RegisterEventSourceW(None, source)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())

        return handle

    def report(self, handle: int, level: int, event_id: int, message: str) -> None:
        strings = (LPCWSTR * 1)(message)
        if not advapi32.ReportEventW(handle, _event_type(level), 0, event_id, None, 1, 0, strings, None):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self, handle: int) -> None:
        advapi32.DeregisterEventSource(handle)


def _event_type(level: int) -> int:
    """Type of the event of a logging `level`"""
    if level >= logging.ERROR:
        return EVENTLOG_ERROR_TYPE
    if level >= logging.WARNING:
        return EVENTLOG_WARNING_TYPE
    return EVENTLOG_INFORMATION_TYPE
