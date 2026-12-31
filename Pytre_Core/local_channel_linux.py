"""
Linux side of the local sign-in channel (see local_channel.py): a Unix socket of the abstract namespace.

- No file: the name is freed with the process, and only the processes of this machine can reach it (of its network
  namespace: not with PrivateNetwork= in a systemd unit). A second server on the same name fails to bind.
- SOCK_SEQPACKET keeps the boundaries of the messages, as the message mode of the Windows named pipe: one request,
  one recv().
- The server reads the uid of the process connected (SO_PEERCRED), given by the kernel: the client can't choose it.
"""

import pwd
import socket
import struct
import sys
import threading

from Pytre_Core.i18n import N_, translatable_err
from Pytre_Core.local_channel_protocol import (
    IO_TIMEOUT_SECS,
    MAX_MESSAGE_BYTES,
    ClientConnection,
    LocalChannelError,
    LocalChannelUnavailableError,
    LocalSignInError,
)
from Pytre_Core.system_errors import connection_error

if not sys.platform.startswith("linux"):
    raise ImportError("Linux only")

ACCEPT_POLL: float = 0.5  # secs between two checks of a stop request


def _address(name: str) -> str:
    return "\0" + name  # leading null byte: abstract namespace


# ------------------------------------------------------------------------------------------
# Server side
# ------------------------------------------------------------------------------------------
class LinuxListener:
    """Unix socket of the abstract namespace: no file, freed with the process; only local processes can reach it"""

    def __init__(self, name: str):
        self._address: str = _address(name)
        self._sock: socket.socket | None = None
        self._stopping = threading.Event()

    def open(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            sock.bind(self._address)
            sock.listen(8)
        except OSError as e:
            sock.close()
            raise LocalChannelError(f"Channel '{self._address[1:]}' can't be opened, already in use? {e}") from e

        sock.settimeout(ACCEPT_POLL)
        self._sock = sock

    def accept(self) -> ClientConnection | None:
        if self._sock is None:
            raise LocalChannelError("Channel not opened")

        while not self._stopping.is_set():
            try:
                client, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError as e:
                raise LocalChannelError(f"Waiting for a client failed: {e}") from e

            client.settimeout(IO_TIMEOUT_SECS)

            return _LinuxConnection(client)

        return None

    def stop(self) -> None:
        self._stopping.set()

    def release(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None


class _LinuxConnection:
    def __init__(self, sock: socket.socket):
        self._sock: socket.socket = sock

    def receive(self) -> bytes:
        try:
            data = self._sock.recv(MAX_MESSAGE_BYTES + 1)
        except OSError as e:  # TimeoutError included
            raise LocalChannelError(f"Reading the request failed: {e}") from e

        if not data:
            raise LocalChannelError("Client gone before sending its request")
        if len(data) > MAX_MESSAGE_BYTES:
            raise LocalChannelError("Request too large")

        return data

    def account_name(self) -> str:
        credentials = self._sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _pid, uid, _gid = struct.unpack("3i", credentials)
        try:
            return pwd.getpwuid(uid).pw_name
        except KeyError as e:
            raise LocalChannelError(f"No account with the uid {uid}") from e

    def send(self, data: bytes) -> None:
        try:
            self._sock.sendall(data)
        except OSError as e:
            raise LocalChannelError(f"Sending the answer failed: {e}") from e

    def close(self) -> None:
        self._sock.close()


# ------------------------------------------------------------------------------------------
# Client side
# ------------------------------------------------------------------------------------------
def exchange(name: str, request: bytes, timeout: float) -> bytes:
    """Sends `request` to the server of the channel `name`, its answer. Raises LocalSignInError."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as sock:
        sock.settimeout(timeout)
        try:
            sock.connect(_address(name))
        except (FileNotFoundError, ConnectionRefusedError) as e:
            msg = N_("No server with local sign-in enabled on this port")
            raise translatable_err(LocalChannelUnavailableError, msg) from e
        except OSError as e:
            msg = N_("Couldn't reach the server: {error}")
            raise translatable_err(LocalChannelUnavailableError, msg, error=connection_error(e)) from e

        try:
            sock.sendall(request)
            answer = sock.recv(MAX_MESSAGE_BYTES + 1)
        except TimeoutError as e:
            raise translatable_err(LocalChannelUnavailableError, N_("The server didn't answer in time")) from e
        except OSError as e:
            msg = N_("Exchange with the server failed: {error}")
            raise translatable_err(LocalChannelUnavailableError, msg, error=connection_error(e)) from e

    if len(answer) > MAX_MESSAGE_BYTES:
        raise LocalSignInError("Answer of the server too large")

    return answer
