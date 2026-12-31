"""
Channel of the "Local" sign-in: a client running on the server's machine gets a session without any password, the
server learning its account from the system rather than from the client.
- Windows: a named pipe, the server reads the account of the client's security token, at the identification level
  only (it knows who the client is, but can't act on its behalf). See local_channel_windows.py.
- Linux: a Unix socket of the abstract namespace, the server reads the uid of the process connected (SO_PEERCRED).
  See local_channel_linux.py.

One channel per server port, refusing the clients of other machines. The format of the exchanges, and the errors,
are in local_channel_protocol.py. The server side is blocking: open() it at startup, run serve() in a thread,
close() it from another one.
"""

import logging
import sys
import threading
from collections.abc import Callable
from typing import Any

from Pytre_Core.i18n import N_, translatable_err
from Pytre_Core.local_channel_protocol import (
    CLIENT_TIMEOUT_SECS,
    ChannelListener,
    ClientConnection,
    LocalChannelError,
    LocalChannelFatalError,
    LocalSignInError,
    SessionTokens,
    SignInErrorCode,
    channel_name,
    encode_message,
    is_supported_request,
    sign_in_request,
)
from Pytre_Core.utils import log as _log


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


# ------------------------------------------------------------------------------------------
# Imports depending on the platform
# ------------------------------------------------------------------------------------------
def _unsupported_exchange(name: str, request: bytes, timeout: float) -> bytes:
    """Client side of a platform without local sign-in"""
    raise translatable_err(LocalSignInError, N_("Local sign-in isn't supported on {platform}"), platform=sys.platform)


def _unsupported_listener(name: str) -> ChannelListener:
    """Server side of a platform without local sign-in"""
    raise LocalChannelError(f"Local sign-in isn't supported on {sys.platform}")


if sys.platform == "win32":
    from Pytre_Core.local_channel_windows import WindowsListener as PlatformListener, exchange
elif sys.platform.startswith("linux"):
    from Pytre_Core.local_channel_linux import LinuxListener as PlatformListener, exchange
else:  # not supported: the module still imports, the client and the server raise once used
    exchange = _unsupported_exchange
    PlatformListener = _unsupported_listener


# ------------------------------------------------------------------------------------------
# Client side
# ------------------------------------------------------------------------------------------
def request_local_session(port: int, timeout: float = CLIENT_TIMEOUT_SECS) -> SessionTokens:
    """A new session from the server listening on `port` of this machine, for the account running this process.
    Raises LocalSignInError: LocalChannelUnavailableError, LocalSignInRefusedError."""
    answer = exchange(channel_name(port), sign_in_request(), timeout)

    return SessionTokens.from_answer(answer)


# ------------------------------------------------------------------------------------------
# Server side
# ------------------------------------------------------------------------------------------
class LocalChannelServer:
    """Answers the sign-in requests on the channel of `port`, `handler` deciding for each account"""

    def __init__(self, port: int, handler: Callable[[str], dict[str, Any]]):
        """`handler` gets the name of the client's account, as the system tells it in the format of
        Users.get_current_username(), and returns the answer: SessionTokens.to_answer() or SignInErrorCode.to_answer().
        It's called from the thread running serve(), one client at a time, and for a supported request only. An
        exception it raises is logged, and the client gets a server error. Raises LocalChannelError if the platform
        has no local sign-in channel."""
        self.name: str = channel_name(port)
        self._handler: Callable[[str], dict[str, Any]] = handler
        self._listener: ChannelListener = PlatformListener(self.name)
        self._lock = threading.Lock()
        self._serving: bool = False
        self._closed: bool = False

    def open(self) -> None:
        """Takes the channel's name. Raises LocalChannelError, e.g. if another process already has it."""
        self._listener.open()

    def serve(self) -> None:
        """Answers the clients one at a time until close(). Blocking: to run in its own thread."""
        with self._lock:
            if self._closed:
                return
            self._serving = True

        try:
            while (connection := self._listener.accept()) is not None:
                try:
                    self._answer(connection)
                except LocalChannelFatalError:
                    raise
                except Exception as e:  # one client must never stop the channel
                    log(f"Local sign-in channel: exchange with a client failed: {e}", logging.WARNING)
                finally:
                    connection.close()
        finally:
            self._listener.release()

    def close(self) -> None:
        """Stops serve() and frees the channel, from any thread"""
        with self._lock:
            self._closed = True
            serving = self._serving

        self._listener.stop()
        if not serving:
            self._listener.release()  # otherwise serve() frees it as it ends

    def _answer(self, connection: ClientConnection) -> None:
        request = connection.receive()

        if not is_supported_request(request):
            answer = SignInErrorCode.REFUSED.to_answer("Unsupported request: client and server versions differ")
            connection.send(encode_message(answer))
            return

        try:
            account_name = connection.account_name()
        except LocalChannelFatalError:
            raise
        except LocalChannelError as e:
            log(f"Local sign-in refused, the client's account couldn't be found: {e}", logging.WARNING)
            answer = SignInErrorCode.REFUSED.to_answer("The account of this session couldn't be identified")
        else:
            answer = self._handler_answer(account_name)

        connection.send(encode_message(answer))

    def _handler_answer(self, account_name: str) -> dict[str, Any]:
        try:
            return self._handler(account_name)
        except Exception as e:
            log(f"Local sign-in of '{account_name}' failed: {e}", logging.ERROR)
            return SignInErrorCode.SERVER_ERROR.to_answer("Server error, see its logs")
