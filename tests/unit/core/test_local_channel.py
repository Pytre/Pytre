"""
Tests for Pytre_Core/local_channel.py, with the channel of the platform running them (local_channel_linux.py or
local_channel_windows.py): a real server and a real client of this machine, the account the server sees being the
one running the tests.
"""

import socket
import sys
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any

import pytest

import Pytre_Core.local_channel as local_channel_module
from Pytre_Core import i18n
from Pytre_Core.i18n import Language, activate_language, translated_msg
from Pytre_Core.local_channel import LocalChannelServer, request_local_session
from Pytre_Core.local_channel_protocol import (
    MAX_MESSAGE_BYTES,
    LocalChannelError,
    LocalChannelUnavailableError,
    LocalSignInError,
    LocalSignInRefusedError,
    SessionTokens,
    SignInErrorCode,
    channel_name,
)
from Pytre_Core.users import Users

IS_WINDOWS = sys.platform == "win32"
CHANNEL_SUPPORTED = IS_WINDOWS or sys.platform.startswith("linux")

pytestmark = pytest.mark.unit
channel_supported = pytest.mark.skipif(not CHANNEL_SUPPORTED, reason="no local sign-in channel on this platform")


def tokens_of(account: str) -> dict[str, Any]:
    return SessionTokens(f"refresh-{account}", f"access-{account}").to_answer()


@contextmanager
def serving(port: int, handler: Callable[[str], dict[str, Any]] = tokens_of) -> Generator[LocalChannelServer]:
    """A server answering on the channel of `port` in a thread, closed at the end"""
    server = LocalChannelServer(port, handler)
    server.open()
    thread = threading.Thread(target=server.serve, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.close()
        thread.join(5)
        assert not thread.is_alive()


@contextmanager
def raw_client(port: int) -> Generator[Callable[[bytes], object]]:
    """A client of the channel of `port` sending what the test wants, through `send`, or nothing at all"""
    if IS_WINDOWS:
        with open(rf"\\.\pipe\{channel_name(port)}", "r+b", buffering=0) as pipe:
            yield pipe.write
    else:
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as sock:
            sock.connect("\0" + channel_name(port))
            yield sock.sendall


@pytest.fixture
def short_io_timeout(monkeypatch) -> None:
    """The wait of the server on a client, shortened"""
    platform_module = "Pytre_Core.local_channel_windows" if IS_WINDOWS else "Pytre_Core.local_channel_linux"
    monkeypatch.setattr(f"{platform_module}.IO_TIMEOUT_SECS", 0.3)


# ================================================================================
# Sign-in
# ================================================================================


@channel_supported
def test_session_for_the_account_running_the_client(channel_port):
    """The account comes from the system, in the format of the hybrid client: never from the client's request"""
    seen: list[str] = []

    def handler(account: str) -> dict[str, Any]:
        seen.append(account)
        return tokens_of(account)

    with serving(channel_port, handler):
        session = request_local_session(channel_port)

    account = Users.get_current_username()
    assert seen == [account]
    assert session == SessionTokens(f"refresh-{account}", f"access-{account}")


@channel_supported
def test_refusal_of_the_server_reaches_the_client(channel_port):
    with (
        serving(channel_port, lambda account: SignInErrorCode.REFUSED.to_answer(f"No account '{account}'")),
        pytest.raises(LocalSignInRefusedError, match="No account"),
    ):
        request_local_session(channel_port)


@channel_supported
def test_handler_error_is_a_server_error_and_the_channel_goes_on(channel_port):
    calls: list[str] = []

    def handler(account: str) -> dict[str, Any]:
        calls.append(account)
        if len(calls) == 1:
            raise RuntimeError("database locked")
        return tokens_of(account)

    with serving(channel_port, handler):
        with pytest.raises(LocalSignInError, match="Server error") as raised:
            request_local_session(channel_port)
        assert not isinstance(raised.value, LocalSignInRefusedError)

        assert request_local_session(channel_port).refresh_token.startswith("refresh-")


@channel_supported
def test_no_server_on_the_port(channel_port):
    with pytest.raises(LocalChannelUnavailableError):
        request_local_session(channel_port)


@channel_supported
def test_no_server_on_the_port_is_told_in_the_language_of_the_user(channel_port, monkeypatch):
    monkeypatch.setattr(i18n, "_translator", i18n._translator)  # activate_language() changes the state of i18n
    monkeypatch.setattr(i18n, "_active", i18n._active)
    activate_language(Language.FR)

    with pytest.raises(LocalChannelUnavailableError) as raised:
        request_local_session(channel_port)

    assert translated_msg(raised.value) == "Aucun serveur avec la connexion locale activée sur ce port"
    assert str(raised.value) == "No server with local sign-in enabled on this port"  # the logs stay in English


# ================================================================================
# Channel
# ================================================================================


@channel_supported
def test_a_channel_already_taken_cant_be_opened(channel_port):
    """Another process, e.g. a fake server of another user, holding the name: the server must not start"""
    with serving(channel_port), pytest.raises(LocalChannelError):
        LocalChannelServer(channel_port, tokens_of).open()


@channel_supported
@pytest.mark.usefixtures("short_io_timeout")
def test_stalled_client_is_dropped_then_the_next_one_served(channel_port):
    with serving(channel_port), raw_client(channel_port):  # connected, never sends anything
        started = time.monotonic()
        session = request_local_session(channel_port)

    assert session.refresh_token.startswith("refresh-")
    assert time.monotonic() - started < 5  # waited for the stalled client's timeout only


@channel_supported
def test_unsupported_version_answer(channel_port, monkeypatch):
    """A client of another version gets an explicit refusal, not a timeout"""
    monkeypatch.setattr(local_channel_module, "sign_in_request", lambda: b'{"version": 999}')

    with serving(channel_port), pytest.raises(LocalSignInRefusedError, match="versions differ"):
        request_local_session(channel_port)


@channel_supported
@pytest.mark.usefixtures("short_io_timeout")
def test_request_too_large_is_dropped_then_the_next_client_served(channel_port):
    with serving(channel_port):
        with raw_client(channel_port) as send:
            send(b"x" * (MAX_MESSAGE_BYTES + 1))

        assert request_local_session(channel_port).refresh_token.startswith("refresh-")


@channel_supported
def test_close_stops_the_server_and_frees_the_channel(channel_port):
    with serving(channel_port):
        pass  # serving() checks the thread ended

    with serving(channel_port):  # free again
        assert request_local_session(channel_port).refresh_token.startswith("refresh-")


@channel_supported
def test_close_before_serve_frees_the_channel(channel_port):
    server = LocalChannelServer(channel_port, tokens_of)
    server.open()
    server.close()

    server.serve()  # returns at once: closed

    with serving(channel_port):
        assert request_local_session(channel_port).refresh_token.startswith("refresh-")


# ================================================================================
# Platform without a channel
# ================================================================================


def test_client_on_an_unsupported_platform_raises(monkeypatch):
    monkeypatch.setattr(local_channel_module, "exchange", local_channel_module._unsupported_exchange)

    with pytest.raises(LocalSignInError, match="isn't supported"):
        request_local_session(8000)


def test_server_on_an_unsupported_platform_raises(monkeypatch):
    monkeypatch.setattr(local_channel_module, "PlatformListener", local_channel_module._unsupported_listener)

    with pytest.raises(LocalChannelError, match="isn't supported"):
        LocalChannelServer(8000, tokens_of)
