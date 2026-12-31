"""
Tests for Pytre_Core/system_errors.py - the errors of the system given a text of their own, translatable, in place of
the system's one, whose language is the system's
"""

import socket

import httpx2
import pytest

from Pytre_Core import i18n
from Pytre_Core.i18n import Language, activate_language, translated_msg
from Pytre_Core.system_errors import DescribedSystemError, connection_error, file_error

SYSTEM_TEXT = "Aucune connexion n'a pu être établie car l'ordinateur cible l'a expressément refusée"  # as Windows'


@pytest.fixture
def restore_active_language(monkeypatch):
    """activate_language() changes the state of the module: the test gets back the one it started with"""
    monkeypatch.setattr(i18n, "_translator", i18n._translator)
    monkeypatch.setattr(i18n, "_active", i18n._active)


def caused_by[E: BaseException](error: E, cause: BaseException | None) -> E:
    """`error` raised from `cause`, as httpx2 raises its errors from the ones of the system"""
    error.__cause__ = cause
    return error


def with_winerror[E: OSError](error: E, winerror: int) -> E:
    """`error` as Windows raises it, with its code of Windows"""
    setattr(error, "winerror", winerror)  # an attribute of OSError on Windows only: type checkers refuse it elsewhere
    return error


# ================================================================================
# connection_error
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(
    ("error", "msgid", "detail"),
    [
        (
            caused_by(httpx2.ConnectError(SYSTEM_TEXT), ConnectionRefusedError(111, SYSTEM_TEXT)),
            "connection refused, the server may not be running",
            "ConnectionRefusedError 111",
        ),
        (
            caused_by(httpx2.ConnectError(SYSTEM_TEXT), socket.gaierror(-2, SYSTEM_TEXT)),
            "unknown host name",
            "gaierror -2",
        ),
        (
            caused_by(httpx2.ReadError(SYSTEM_TEXT), ConnectionResetError(104, SYSTEM_TEXT)),
            "connection closed by the server",
            "ConnectionResetError 104",
        ),
        (
            caused_by(httpx2.ReadError(SYSTEM_TEXT), ConnectionAbortedError(103, SYSTEM_TEXT)),
            "connection closed by the server",
            "ConnectionAbortedError 103",
        ),
        (httpx2.ConnectTimeout(SYSTEM_TEXT), "no answer in time", "ConnectTimeout"),
        (httpx2.ConnectError(SYSTEM_TEXT), "unable to connect", "ConnectError"),
        (httpx2.RemoteProtocolError(SYSTEM_TEXT), "network error", "RemoteProtocolError"),
    ],
)
def test_connection_error_gives_its_own_text_with_the_type_and_code_of_the_error(error, msgid, detail):
    described = connection_error(error)

    assert isinstance(described, DescribedSystemError)
    assert str(described) == f"{msgid} ({detail})"
    assert translated_msg(described) == msgid


@pytest.mark.unit
def test_connection_error_prefers_the_windows_code_to_errno():
    """On Windows, an error of the system has both: errno, from the C library, and winerror, the one of Windows"""
    cause = with_winerror(ConnectionRefusedError(111, SYSTEM_TEXT), 10061)

    described = connection_error(caused_by(httpx2.ConnectError(SYSTEM_TEXT), cause))

    assert str(described) == "connection refused, the server may not be running (ConnectionRefusedError 10061)"


@pytest.mark.unit
def test_connection_error_finds_the_error_of_the_system_through_the_causes_and_contexts():
    """httpx2 raises its error from the one of its transport, itself raised from or during the system's one"""
    transport_error = Exception("transport")
    transport_error.__context__ = ConnectionRefusedError(111, SYSTEM_TEXT)

    described = connection_error(caused_by(httpx2.ConnectError(SYSTEM_TEXT), transport_error))

    assert translated_msg(described) == "connection refused, the server may not be running"


@pytest.mark.unit
def test_connection_error_ends_on_causes_making_a_loop():
    first, second = Exception("first"), Exception("second")
    first.__cause__, second.__cause__ = second, first

    described = connection_error(caused_by(httpx2.ConnectError(SYSTEM_TEXT), first))

    assert str(described) == "unable to connect (ConnectError)"


@pytest.mark.unit
def test_connection_error_shows_no_text_of_the_system_once_translated(restore_active_language):
    activate_language(Language.FR)
    error = caused_by(httpx2.ConnectError(SYSTEM_TEXT), ConnectionRefusedError(111, SYSTEM_TEXT))

    described = connection_error(error)

    assert translated_msg(described) == "connexion refusée, le serveur n'est peut-être pas démarré"
    assert str(described).startswith("connection refused")  # the logs stay in English


@pytest.mark.unit
def test_connection_error_knows_a_timeout_of_the_system():
    """A connection made without httpx2, e.g. through a named pipe, only has the error of the system"""
    described = connection_error(caused_by(Exception("read"), TimeoutError()))

    assert str(described) == "no answer in time (TimeoutError)"


@pytest.mark.unit
def test_connection_error_falls_back_on_a_network_error_for_any_other_error():
    described = connection_error(ValueError(SYSTEM_TEXT))

    assert str(described) == "network error (ValueError)"
    assert translated_msg(described) == "network error"


# ================================================================================
# file_error
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(
    ("error", "msgid", "detail"),
    [
        (PermissionError(13, SYSTEM_TEXT), "access denied", "PermissionError 13"),
        (with_winerror(PermissionError(13, SYSTEM_TEXT), 32), "file in use by another program", "PermissionError 32"),
        (with_winerror(PermissionError(13, SYSTEM_TEXT), 33), "file in use by another program", "PermissionError 33"),
        (FileNotFoundError(2, SYSTEM_TEXT), "file or folder not found", "FileNotFoundError 2"),
        (FileExistsError(17, SYSTEM_TEXT), "file or folder already exists", "FileExistsError 17"),
        (OSError(28, SYSTEM_TEXT), "no space left on the disk", "OSError 28"),
        (with_winerror(OSError(22, SYSTEM_TEXT), 112), "no space left on the disk", "OSError 112"),
    ],
)
def test_file_error_knows_the_errors_of_files(error, msgid, detail):
    """A file in use is a PermissionError on Windows: told apart by its code of Windows, not shown as access denied"""
    described = file_error(error)

    assert isinstance(described, DescribedSystemError)
    assert str(described) == f"{msgid} ({detail})"
    assert translated_msg(described) == msgid


@pytest.mark.unit
def test_file_error_finds_the_error_of_the_system_through_the_causes():
    described = file_error(caused_by(Exception("rename"), PermissionError(13, SYSTEM_TEXT)))

    assert str(described) == "access denied (PermissionError 13)"


@pytest.mark.unit
def test_file_error_falls_back_on_a_system_error():
    described = file_error(OSError(5, SYSTEM_TEXT))

    assert str(described) == "system error (OSError 5)"
    assert translated_msg(described) == "system error"


@pytest.mark.unit
def test_file_error_falls_back_without_any_error_of_the_system():
    described = file_error(ValueError(SYSTEM_TEXT))

    assert str(described) == "system error (ValueError)"
