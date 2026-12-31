"""
Windows side of the local sign-in channel (see local_channel.py): a named pipe, through ctypes.

- The server creates a single instance of the pipe, as its first one (an existing pipe of the same name, e.g. made
  by another user while the server was stopped, makes it fail) and never closes it while serving: nobody else can
  create another instance of it. Other machines are refused (PIPE_REJECT_REMOTE_CLIENTS).
- The signed-in users may read and write the pipe, not create instances of it (no FILE_CREATE_PIPE_INSTANCE).
- The client asks for the identification level: the server can read the account of its token, not act on its
  behalf. The server reads only the SID while impersonating, then reverts to itself to look up the name: at the
  identification level the client's token can't be used to call the LSA.
- Every wait is overlapped and bounded: a stalled client can't hold the channel, and close() stops it at once.
"""

import ctypes
import sys
from ctypes import POINTER
from ctypes.wintypes import BOOL, DWORD, HANDLE, HLOCAL, INT, LPCVOID, LPCWSTR, LPVOID, LPWSTR, PULONG, ULONG

from Pytre_Core.i18n import N_, translatable_err
from Pytre_Core.local_channel_protocol import (
    IO_TIMEOUT_SECS,
    MAX_MESSAGE_BYTES,
    ClientConnection,
    LocalChannelError,
    LocalChannelFatalError,
    LocalChannelUnavailableError,
    LocalSignInError,
)
from Pytre_Core.system_errors import connection_error

if sys.platform != "win32":
    raise ImportError("Windows only")

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
netapi32 = ctypes.WinDLL("netapi32")  # its functions return their error code

INVALID_HANDLE_VALUE = HANDLE(-1).value
INFINITE = 0xFFFFFFFF
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 0x102

# pipe
PIPE_ACCESS_DUPLEX = 0x3
FILE_FLAG_FIRST_PIPE_INSTANCE = 0x80000
FILE_FLAG_OVERLAPPED = 0x40000000
PIPE_TYPE_MESSAGE = 0x4
PIPE_READMODE_MESSAGE = 0x2
PIPE_REJECT_REMOTE_CLIENTS = 0x8

# client access, without GENERIC_WRITE which includes FILE_CREATE_PIPE_INSTANCE
GENERIC_READ = 0x80000000
FILE_WRITE_DATA = 0x2
FILE_WRITE_ATTRIBUTES = 0x100  # to set the read mode of the pipe
OPEN_EXISTING = 3
SECURITY_SQOS_PRESENT = 0x100000
SECURITY_IDENTIFICATION = 0x10000

# signed-in users (AU): FILE_READ_DATA, FILE_WRITE_DATA, FILE_READ_EA, FILE_READ_ATTRIBUTES, FILE_WRITE_ATTRIBUTES,
# READ_CONTROL and SYNCHRONIZE, but not FILE_CREATE_PIPE_INSTANCE; full access to SYSTEM, the administrators and
# the account of the server (owner)
PIPE_SDDL = "D:P(A;;0x12018b;;;AU)(A;;FA;;;SY)(A;;FA;;;BA)(A;;FA;;;OW)"
SDDL_REVISION_1 = 1

# errors
ERROR_FILE_NOT_FOUND = 2
ERROR_ACCESS_DENIED = 5
ERROR_BROKEN_PIPE = 109
ERROR_PIPE_BUSY = 231
ERROR_NO_DATA = 232
ERROR_MORE_DATA = 234
ERROR_PIPE_CONNECTED = 535
ERROR_IO_PENDING = 997

# accounts
TOKEN_QUERY = 0x8
TOKEN_USER_CLASS = 1  # TOKEN_INFORMATION_CLASS.TokenUser
SID_TYPE_USER = 1  # SID_NAME_USE.SidTypeUser
DS_IS_FLAT_NAME = 0x10000  # DsGetDcNameW: the domain given is a NetBIOS name
DS_RETURN_DNS_NAME = 0x40000000  # DsGetDcNameW: the names returned are DNS names


class OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_void_p),
        ("InternalHigh", ctypes.c_void_p),
        ("Offset", DWORD),
        ("OffsetHigh", DWORD),
        ("hEvent", HANDLE),
    ]


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", DWORD),
        ("lpSecurityDescriptor", LPVOID),
        ("bInheritHandle", BOOL),
    ]


class DOMAIN_CONTROLLER_INFOW(ctypes.Structure):
    _fields_ = [
        ("DomainControllerName", LPWSTR),
        ("DomainControllerAddress", LPWSTR),
        ("DomainControllerAddressType", ULONG),
        ("DomainGuid", DWORD * 4),  # GUID: 16 bytes aligned on 4
        ("DomainName", LPWSTR),
        ("DnsForestName", LPWSTR),
        ("Flags", ULONG),
        ("DcSiteName", LPWSTR),
        ("ClientSiteName", LPWSTR),
    ]


def _declare(dll: ctypes.WinDLL, name: str, restype, *argtypes) -> None:
    function = getattr(dll, name)
    function.restype, function.argtypes = restype, list(argtypes)


LPOVERLAPPED = POINTER(OVERLAPPED)
PSECURITY_ATTRIBUTES = POINTER(SECURITY_ATTRIBUTES)
LPDWORD = POINTER(DWORD)
LPHANDLE = POINTER(HANDLE)
PLPVOID = POINTER(LPVOID)
PDOMAIN_CONTROLLER_INFOW = POINTER(DOMAIN_CONTROLLER_INFOW)

# the Windows functions used, with their return type then their arguments
# fmt: off
_declare(kernel32, "CreateNamedPipeW", HANDLE, LPCWSTR, DWORD, DWORD, DWORD, DWORD, DWORD, DWORD, PSECURITY_ATTRIBUTES)
_declare(kernel32, "ConnectNamedPipe", BOOL, HANDLE, LPOVERLAPPED)
_declare(kernel32, "DisconnectNamedPipe", BOOL, HANDLE)
_declare(kernel32, "CreateFileW", HANDLE, LPCWSTR, DWORD, DWORD, LPVOID, DWORD, DWORD, HANDLE)
_declare(kernel32, "WaitNamedPipeW", BOOL, LPCWSTR, DWORD)
_declare(kernel32, "SetNamedPipeHandleState", BOOL, HANDLE, LPDWORD, LPDWORD, LPDWORD)
_declare(kernel32, "ReadFile", BOOL, HANDLE, LPVOID, DWORD, LPDWORD, LPOVERLAPPED)
_declare(kernel32, "WriteFile", BOOL, HANDLE, LPCVOID, DWORD, LPDWORD, LPOVERLAPPED)
_declare(kernel32, "GetOverlappedResult", BOOL, HANDLE, LPOVERLAPPED, LPDWORD, BOOL)
_declare(kernel32, "CancelIoEx", BOOL, HANDLE, LPOVERLAPPED)
_declare(kernel32, "CreateEventW", HANDLE, LPVOID, BOOL, BOOL, LPCWSTR)
_declare(kernel32, "SetEvent", BOOL, HANDLE)
_declare(kernel32, "ResetEvent", BOOL, HANDLE)
_declare(kernel32, "WaitForMultipleObjects", DWORD, DWORD, LPHANDLE, BOOL, DWORD)
_declare(kernel32, "CloseHandle", BOOL, HANDLE)
_declare(kernel32, "LocalFree", HLOCAL, HLOCAL)
_declare(kernel32, "GetCurrentThread", HANDLE)
_declare(kernel32, "GetComputerNameW", BOOL, LPWSTR, LPDWORD)
_declare(advapi32, "ConvertStringSecurityDescriptorToSecurityDescriptorW", BOOL, LPCWSTR, DWORD, PLPVOID, PULONG)
_declare(advapi32, "ImpersonateNamedPipeClient", BOOL, HANDLE)
_declare(advapi32, "RevertToSelf", BOOL)
_declare(advapi32, "OpenThreadToken", BOOL, HANDLE, DWORD, BOOL, LPHANDLE)
_declare(advapi32, "GetTokenInformation", BOOL, HANDLE, INT, LPVOID, DWORD, LPDWORD)
_declare(advapi32, "GetLengthSid", DWORD, LPVOID)
_declare(advapi32, "CopySid", BOOL, DWORD, LPVOID, LPVOID)
_declare(advapi32, "LookupAccountSidW", BOOL, LPCWSTR, LPVOID, LPWSTR, LPDWORD, LPWSTR, LPDWORD, POINTER(INT))
_declare(netapi32, "DsGetDcNameW", DWORD, LPCWSTR, LPCWSTR, LPVOID, LPCWSTR, ULONG, POINTER(PDOMAIN_CONTROLLER_INFOW))
_declare(netapi32, "NetApiBufferFree", DWORD, LPVOID)
# fmt: on


def _last_error(action: str) -> str:
    code = ctypes.get_last_error()
    return f"{action} failed: [{code}] {ctypes.FormatError(code).strip()}"


def _pipe_path(name: str) -> str:
    return rf"\\.\pipe\{name}"


def _ms(secs: float | None) -> int:
    """Milliseconds of a wait, INFINITE for None"""
    return INFINITE if secs is None else max(0, int(secs * 1000))


class _Stopped(LocalChannelError):
    """The server is closing the channel"""


def _new_event() -> int:
    """A manual-reset event, not signaled"""
    event = kernel32.CreateEventW(None, True, False, None)
    if not event:
        raise OSError(_last_error("CreateEventW"))

    return event


# ------------------------------------------------------------------------------------------
# Overlapped I/O
# ------------------------------------------------------------------------------------------
def _start(started: bool) -> None:
    """Raises OSError unless the operation just started is done or pending"""
    if not started and ctypes.get_last_error() != ERROR_IO_PENDING:
        raise ctypes.WinError(ctypes.get_last_error())


def _finish(handle: int, overlapped: OVERLAPPED, stop_event: int | None, timeout: float | None) -> int:
    """Waits for the operation of `overlapped` on `handle` (no time limit with `timeout` None), bytes transferred.
    Raises _Stopped once `stop_event` is set, TimeoutError, OSError (its winerror e.g. ERROR_MORE_DATA)."""
    events = [overlapped.hEvent] if stop_event is None else [overlapped.hEvent, stop_event]
    handles = (HANDLE * len(events))(*events)
    result = kernel32.WaitForMultipleObjects(len(events), handles, False, _ms(timeout))
    wait_error = _last_error("WaitForMultipleObjects")  # before the calls below replace it

    transferred = DWORD(0)
    if result != WAIT_OBJECT_0:
        # cancel, then wait for the cancellation: `overlapped` must not be freed while Windows still uses it
        kernel32.CancelIoEx(handle, ctypes.byref(overlapped))
        kernel32.GetOverlappedResult(handle, ctypes.byref(overlapped), ctypes.byref(transferred), True)
        if result == WAIT_OBJECT_0 + 1:
            raise _Stopped("Channel closing")
        if result == WAIT_TIMEOUT:
            raise TimeoutError("No answer in time")
        raise OSError(wait_error)

    if not kernel32.GetOverlappedResult(handle, ctypes.byref(overlapped), ctypes.byref(transferred), False):
        raise ctypes.WinError(ctypes.get_last_error())

    return transferred.value


def _read(handle: int, event: int, stop_event: int | None, timeout: float) -> bytes:
    """One message of at most MAX_MESSAGE_BYTES. Raises as _finish(), OSError with ERROR_MORE_DATA if larger."""
    buffer = ctypes.create_string_buffer(MAX_MESSAGE_BYTES)
    overlapped = OVERLAPPED(hEvent=event)
    kernel32.ResetEvent(event)
    _start(kernel32.ReadFile(handle, buffer, MAX_MESSAGE_BYTES, None, ctypes.byref(overlapped)))
    transferred = _finish(handle, overlapped, stop_event, timeout)  # before reading the buffer: filled until then
    return buffer.raw[:transferred]


def _write(handle: int, event: int, stop_event: int | None, timeout: float, data: bytes) -> None:
    overlapped = OVERLAPPED(hEvent=event)
    kernel32.ResetEvent(event)
    _start(kernel32.WriteFile(handle, data, len(data), None, ctypes.byref(overlapped)))
    _finish(handle, overlapped, stop_event, timeout)


# ------------------------------------------------------------------------------------------
# Server side
# ------------------------------------------------------------------------------------------
class WindowsListener:
    """Single instance of the pipe, reused for each client (see the module's docstring)"""

    def __init__(self, name: str):
        self._path: str = _pipe_path(name)
        self._pipe: int | None = None
        self._io_event: int | None = None
        self._stop_event: int | None = None

    def open(self) -> None:
        descriptor = LPVOID()
        if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            PIPE_SDDL, SDDL_REVISION_1, ctypes.byref(descriptor), None
        ):
            raise LocalChannelError(_last_error("ConvertStringSecurityDescriptorToSecurityDescriptorW"))
        try:
            attributes = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), descriptor, False)
            pipe = kernel32.CreateNamedPipeW(
                self._path,
                PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE | FILE_FLAG_OVERLAPPED,
                PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_REJECT_REMOTE_CLIENTS,
                1,  # max instances
                MAX_MESSAGE_BYTES,
                MAX_MESSAGE_BYTES,
                0,
                ctypes.byref(attributes),
            )
            error = None if pipe != INVALID_HANDLE_VALUE else _last_error("CreateNamedPipeW")
        finally:
            kernel32.LocalFree(descriptor)

        if error:
            raise LocalChannelError(f"Channel '{self._path}' can't be opened, already in use? {error}")

        self._pipe = pipe
        try:
            self._io_event, self._stop_event = _new_event(), _new_event()
        except OSError as e:
            self.release()
            raise LocalChannelError(str(e)) from e

    def accept(self) -> ClientConnection | None:
        if self._pipe is None or self._io_event is None or self._stop_event is None:
            raise LocalChannelError("Channel not opened")

        overlapped = OVERLAPPED(hEvent=self._io_event)
        kernel32.ResetEvent(self._io_event)
        if not kernel32.ConnectNamedPipe(self._pipe, ctypes.byref(overlapped)):
            error = ctypes.get_last_error()
            if error == ERROR_IO_PENDING:
                try:
                    _finish(self._pipe, overlapped, self._stop_event, None)
                except _Stopped:
                    return None
                except OSError as e:
                    raise LocalChannelError(f"Waiting for a client failed: {e}") from e
            elif error != ERROR_PIPE_CONNECTED:  # a client connected between two calls: fine
                raise LocalChannelError(f"Waiting for a client failed: {ctypes.FormatError(error).strip()}")

        return _WindowsConnection(self._pipe, self._io_event, self._stop_event)

    def stop(self) -> None:
        if self._stop_event is not None:
            kernel32.SetEvent(self._stop_event)

    def release(self) -> None:
        for handle in (self._pipe, self._io_event, self._stop_event):
            if handle:
                kernel32.CloseHandle(handle)
        self._pipe = self._io_event = self._stop_event = None


class _WindowsConnection:
    def __init__(self, pipe: int, io_event: int, stop_event: int):
        self._pipe: int = pipe
        self._io_event: int = io_event
        self._stop_event: int = stop_event

    def receive(self) -> bytes:
        try:
            data = _read(self._pipe, self._io_event, self._stop_event, IO_TIMEOUT_SECS)
        except OSError as e:  # TimeoutError included
            if getattr(e, "winerror", None) == ERROR_MORE_DATA:
                raise LocalChannelError("Request too large") from e
            raise LocalChannelError(f"Reading the request failed: {e}") from e

        if not data:
            raise LocalChannelError("Empty request")

        return data

    def account_name(self) -> str:
        if not advapi32.ImpersonateNamedPipeClient(self._pipe):
            raise LocalChannelError(_last_error("ImpersonateNamedPipeClient"))
        try:
            sid = _thread_token_sid()
        finally:
            if not advapi32.RevertToSelf():
                raise LocalChannelFatalError(_last_error("RevertToSelf"))

        return _account_name(sid)

    def send(self, data: bytes) -> None:
        try:
            _write(self._pipe, self._io_event, self._stop_event, IO_TIMEOUT_SECS, data)
        except OSError as e:
            raise LocalChannelError(f"Sending the answer failed: {e}") from e

        # wait for the client to close its side: disconnecting before it has read the answer would drop it
        try:
            _read(self._pipe, self._io_event, self._stop_event, IO_TIMEOUT_SECS)
        except OSError as e:
            if getattr(e, "winerror", None) not in (ERROR_BROKEN_PIPE, ERROR_NO_DATA):
                raise LocalChannelError(f"Client didn't close the channel: {e}") from e

    def close(self) -> None:
        kernel32.DisconnectNamedPipe(self._pipe)  # the instance is kept for the next client


def _thread_token_sid() -> ctypes.Array:
    """Copy of the SID of the account of the token this thread impersonates"""
    token = HANDLE()
    if not advapi32.OpenThreadToken(kernel32.GetCurrentThread(), TOKEN_QUERY, True, ctypes.byref(token)):
        raise LocalChannelError(_last_error("OpenThreadToken"))
    try:
        size = DWORD(0)
        advapi32.GetTokenInformation(token, TOKEN_USER_CLASS, None, 0, ctypes.byref(size))
        token_user = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, TOKEN_USER_CLASS, token_user, size, ctypes.byref(size)):
            raise LocalChannelError(_last_error("GetTokenInformation"))
    finally:
        kernel32.CloseHandle(token)

    sid = ctypes.c_void_p.from_buffer(token_user).value  # TOKEN_USER starts with the address of the SID
    sid_copy = ctypes.create_string_buffer(advapi32.GetLengthSid(sid))
    if not advapi32.CopySid(len(sid_copy), sid_copy, sid):
        raise LocalChannelError(_last_error("CopySid"))

    return sid_copy


def _account_name(sid: ctypes.Array) -> str:
    """Name of the account of `sid` as Users.get_current_username() gives it: the name alone for an account of this
    machine, dns.domain\\name for a domain account. Raises LocalChannelError, e.g. for a group or a well-known
    account, or if the DNS name of a domain account can't be found."""
    name_size, domain_size, sid_use = DWORD(0), DWORD(0), INT(0)
    advapi32.LookupAccountSidW(
        None, sid, None, ctypes.byref(name_size), None, ctypes.byref(domain_size), ctypes.byref(sid_use)
    )
    name, domain = ctypes.create_unicode_buffer(name_size.value), ctypes.create_unicode_buffer(domain_size.value)
    if not advapi32.LookupAccountSidW(
        None, sid, name, ctypes.byref(name_size), domain, ctypes.byref(domain_size), ctypes.byref(sid_use)
    ):
        raise LocalChannelError(_last_error("LookupAccountSidW"))

    sam_name = f"{domain.value}\\{name.value}"
    if sid_use.value != SID_TYPE_USER:
        raise LocalChannelError(f"'{sam_name}' isn't a user account")

    if domain.value.upper() == _computer_name().upper():
        return name.value  # account of this machine

    return f"{_dns_domain_name(domain.value)}\\{name.value}"


def _dns_domain_name(flat_name: str) -> str:
    """DNS name of the domain whose NetBIOS name is `flat_name`, e.g. corp.example.com for CORP. Asked to the
    Netlogon service of this machine, which works whatever the account of the server, a local one included.
    Raises LocalChannelError."""
    info = PDOMAIN_CONTROLLER_INFOW()
    flags = DS_IS_FLAT_NAME | DS_RETURN_DNS_NAME
    error = netapi32.DsGetDcNameW(None, flat_name, None, None, flags, ctypes.byref(info))
    if error:
        raise LocalChannelError(
            f"DNS name of the domain '{flat_name}': DsGetDcNameW failed: [{error}] {ctypes.FormatError(error).strip()}"
        )
    try:
        return info.contents.DomainName
    finally:
        netapi32.NetApiBufferFree(info)


def _computer_name() -> str:
    size = DWORD(256)
    buffer = ctypes.create_unicode_buffer(size.value)
    if not kernel32.GetComputerNameW(buffer, ctypes.byref(size)):
        raise LocalChannelError(_last_error("GetComputerNameW"))

    return buffer.value


# ------------------------------------------------------------------------------------------
# Client side
# ------------------------------------------------------------------------------------------
def exchange(name: str, request: bytes, timeout: float) -> bytes:
    """Sends `request` to the server of the channel `name`, its answer. Raises LocalSignInError."""
    pipe = _open_client(_pipe_path(name), timeout)
    try:
        mode = DWORD(PIPE_READMODE_MESSAGE)
        if not kernel32.SetNamedPipeHandleState(pipe, ctypes.byref(mode), None, None):
            raise LocalSignInError(_last_error("SetNamedPipeHandleState"))

        event = _new_event()
        try:
            _write(pipe, event, None, timeout, request)
            return _read(pipe, event, None, timeout)
        except TimeoutError as e:
            raise translatable_err(LocalChannelUnavailableError, N_("The server didn't answer in time")) from e
        except OSError as e:
            if getattr(e, "winerror", None) == ERROR_MORE_DATA:
                raise LocalSignInError("Answer of the server too large") from e
            msg = N_("Exchange with the server failed: {error}")
            raise translatable_err(LocalChannelUnavailableError, msg, error=connection_error(e)) from e
        finally:
            kernel32.CloseHandle(event)
    finally:
        kernel32.CloseHandle(pipe)


def _open_client(path: str, timeout: float) -> int:
    """The client end of the pipe, at the identification level. Raises LocalSignInError."""
    for attempt in range(2):
        pipe = kernel32.CreateFileW(
            path,
            GENERIC_READ | FILE_WRITE_DATA | FILE_WRITE_ATTRIBUTES,
            0,
            None,
            OPEN_EXISTING,
            FILE_FLAG_OVERLAPPED | SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION,
            None,
        )
        if pipe != INVALID_HANDLE_VALUE:
            return pipe

        error = ctypes.get_last_error()
        if error == ERROR_FILE_NOT_FOUND:
            msg = N_("No server with local sign-in enabled on this port")
            raise translatable_err(LocalChannelUnavailableError, msg)
        if error == ERROR_PIPE_BUSY and attempt == 0:
            if kernel32.WaitNamedPipeW(path, _ms(timeout)):
                continue  # free again: another client may still take it first, then busy below
            raise translatable_err(LocalChannelUnavailableError, N_("The server is busy, try again"))
        if error == ERROR_ACCESS_DENIED:
            raise translatable_err(LocalSignInError, N_("Access to the local sign-in channel denied"))
        msg = N_("Couldn't reach the server: {error}")
        raise translatable_err(LocalChannelUnavailableError, msg, error=connection_error(ctypes.WinError(error)))

    raise translatable_err(LocalChannelUnavailableError, N_("The server is busy, try again"))
