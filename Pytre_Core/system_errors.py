"""
Errors of the system shown or logged by the app: their text comes from the system, in its language. A known one
gets a translatable text of its own. Its English text, the one of the logs, ends with the type and code of the error
it comes from: the translated one doesn't.
"""

import errno
import socket

import httpx2

from Pytre_Core.i18n import N_, make_translatable

_WINDOWS_FILE_IN_USE: tuple[int, ...] = (32, 33)  # ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION
_WINDOWS_DISK_FULL: tuple[int, ...] = (39, 112)  # ERROR_HANDLE_DISK_FULL, ERROR_DISK_FULL


class DescribedSystemError(Exception):
    """An error with the app's own text in place of the system's, see connection_error() and file_error()"""


# ------------------------------------------------------------------------------------------
# Errors by kind, one function each
# ------------------------------------------------------------------------------------------
def connection_error(error: BaseException) -> DescribedSystemError:
    """`error`, raised by a connection, with a translatable text of its own: its timeouts and failed connections
    known by the type of the error of httpx2 too, or by the error of the system it comes from"""

    os_error = _os_error_of(error)

    if isinstance(error, httpx2.TimeoutException) or isinstance(os_error, TimeoutError):
        msgid = N_("no answer in time")
    elif isinstance(os_error, ConnectionRefusedError):
        msgid = N_("connection refused, the server may not be running")
    elif isinstance(os_error, socket.gaierror):
        msgid = N_("unknown host name")
    elif isinstance(os_error, ConnectionResetError | ConnectionAbortedError):
        msgid = N_("connection closed by the server")
    elif isinstance(error, httpx2.ConnectError):
        msgid = N_("unable to connect")
    else:
        msgid = N_("network error")

    return _described_error(error, os_error, msgid)


def file_error(error: BaseException) -> DescribedSystemError:
    """`error`, raised by an operation on a file or a folder, with a translatable text of its own, from the error of
    the system it comes from"""

    os_error = _os_error_of(error)
    winerror = getattr(os_error, "winerror", None)
    errno_code = getattr(os_error, "errno", None)

    if winerror in _WINDOWS_FILE_IN_USE:  # before PermissionError: Windows raises one for a file in use
        msgid = N_("file in use by another program")
    elif isinstance(os_error, PermissionError):
        msgid = N_("access denied")
    elif isinstance(os_error, FileNotFoundError):
        msgid = N_("file or folder not found")
    elif isinstance(os_error, FileExistsError):
        msgid = N_("file or folder already exists")
    elif errno_code == errno.ENOSPC or winerror in _WINDOWS_DISK_FULL:
        msgid = N_("no space left on the disk")
    else:
        msgid = N_("system error")

    return _described_error(error, os_error, msgid)


# ------------------------------------------------------------------------------------------
# Description of an error, from the error of the system it comes from
# ------------------------------------------------------------------------------------------
def _described_error(error: BaseException, os_error: OSError | None, msgid: str) -> DescribedSystemError:
    """`msgid` as the text of `error`, the type and code of the error it comes from at the end of its English text"""
    code = getattr(os_error, "winerror", None) or getattr(os_error, "errno", None)
    detail = " ".join(str(part) for part in (type(os_error or error).__name__, code) if part)
    return make_translatable(DescribedSystemError(f"{msgid} ({detail})"), msgid)


def _os_error_of(error: BaseException) -> OSError | None:
    """The system's error `error` comes from, `error` itself or one of its causes: None if there's none"""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        if isinstance(current, OSError):
            return current
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return None
