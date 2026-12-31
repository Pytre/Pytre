"""
Format of the data exchanged on the local sign-in channel, between the client and the server of a same machine
(see local_channel.py), and what its platform sides (local_channel_linux.py, local_channel_win.py) provide.

A request and an answer, one JSON object each, at most MAX_MESSAGE_BYTES:
- request: {"version": PROTOCOL_VERSION}, the client's account comes from the system, never from the request;
- answer: {"refresh_token": ..., "access_token": ...}, or {"error": SignInErrorCode, "detail": text for the user}.
"""

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from Pytre_Core.i18n import N_, translatable_err

PROTOCOL_VERSION: int = 1
MAX_MESSAGE_BYTES: int = 64 * 1024  # bytes of a request or an answer
IO_TIMEOUT_SECS: float = 5.0  # secs the server waits on a client: a stalled one can't hold the channel
ANSWER_TIMEOUT_SECS: float = 10.0  # secs the server takes at most to work out an answer
CLIENT_TIMEOUT_SECS: float = ANSWER_TIMEOUT_SECS + IO_TIMEOUT_SECS  # secs the client waits on the server


def channel_name(port: int) -> str:
    """Name of the channel of the server listening on `port`"""
    return f"Pytre_Server_{port}"


# ------------------------------------------------------------------------------------------
# Errors
# ------------------------------------------------------------------------------------------
class LocalChannelError(Exception):
    """Server side: the channel can't be opened, or an exchange with a client failed"""


class LocalChannelFatalError(LocalChannelError):
    """Server side: the channel thread can't be trusted anymore (still running as a client), it must stop"""


class LocalSignInError(Exception):
    """Client side: no session could be obtained"""


class LocalChannelUnavailableError(LocalSignInError):
    """Client side: no server answers on the channel (not running, local sign-in not enabled, or too slow)"""


class LocalSignInRefusedError(LocalSignInError):
    """Client side: the server refused the sign-in, its reason as the message"""


# ------------------------------------------------------------------------------------------
# Messages
# ------------------------------------------------------------------------------------------
def encode_message(message: dict[str, Any]) -> bytes:
    """Raises ValueError if larger than MAX_MESSAGE_BYTES"""
    data = json.dumps(message).encode("utf-8")
    if len(data) > MAX_MESSAGE_BYTES:
        raise ValueError(f"Message of {len(data)} bytes, more than {MAX_MESSAGE_BYTES}")

    return data


def decode_message(data: bytes) -> dict[str, Any] | None:
    """The JSON object of `data`, None if it isn't one"""
    try:
        message = json.loads(data.decode("utf-8"))
    except ValueError:  # UnicodeDecodeError included
        return None

    return message if isinstance(message, dict) else None


def sign_in_request() -> bytes:
    return encode_message({"version": PROTOCOL_VERSION})


def is_supported_request(data: bytes) -> bool:
    """Whether `data` is a request of this version of the protocol"""
    request = decode_message(data)
    return request is not None and request.get("version") == PROTOCOL_VERSION


class SignInErrorCode(StrEnum):
    REFUSED = "refused"  # the account can't sign in this way
    SERVER_ERROR = "server_error"

    def to_answer(self, detail: str) -> dict[str, Any]:
        return {"error": self.value, "detail": detail}


@dataclass(frozen=True)
class SessionTokens:
    refresh_token: str
    access_token: str

    def to_answer(self) -> dict[str, Any]:
        return {"refresh_token": self.refresh_token, "access_token": self.access_token}

    @classmethod
    def from_answer(cls, data: bytes) -> SessionTokens:
        """Raises LocalSignInError: LocalSignInRefusedError if the server refused the sign-in"""
        answer = decode_message(data)
        if answer is None:
            raise LocalSignInError("Invalid answer of the server")

        if "error" in answer:
            detail = str(answer.get("detail") or "")  # the server's own text, in English as all of its texts
            if answer["error"] == SignInErrorCode.REFUSED:
                if detail:
                    raise LocalSignInRefusedError(detail)
                raise translatable_err(LocalSignInRefusedError, N_("Sign-in refused by the server"))
            if detail:
                raise LocalSignInError(detail)
            raise translatable_err(LocalSignInError, N_("Server error"))

        refresh_token = answer.get("refresh_token")
        access_token = answer.get("access_token")
        if (
            not isinstance(refresh_token, str)
            or not isinstance(access_token, str)
            or not refresh_token
            or not access_token
        ):
            raise LocalSignInError("Invalid answer of the server")

        return cls(refresh_token, access_token)


# ------------------------------------------------------------------------------------------
# Platform sides
# ------------------------------------------------------------------------------------------
class ChannelListener(Protocol):
    """Server side of the channel of a platform, named after channel_name(). Only the processes of this machine may
    connect to it, and it holds its name alone: open() fails if another process already has it. Its methods are
    called from the thread running LocalChannelServer.serve(), but stop() which may come from any thread."""

    def open(self) -> None:
        """Takes the channel's name, before any accept(). Raises LocalChannelError if it can't, e.g. another process
        already holds it: the server must not start then."""
        ...

    def accept(self) -> ClientConnection | None:
        """Waits for the next client and returns its connection, or None once stop() is called, even during the
        wait. Raises LocalChannelError if waiting fails."""
        ...

    def stop(self) -> None:
        """Makes the current and the next accept() return None, within a second at most, from any thread"""
        ...

    def release(self) -> None:
        """Frees the channel's name and what it holds, once no accept() runs anymore. Can be called again, and
        without open()."""
        ...


class ClientConnection(Protocol):
    """One client of the channel, served by the server then closed: a request, then an answer, one message each.
    No call waits on the client more than IO_TIMEOUT_SECS: a stalled client can't hold the channel."""

    def receive(self) -> bytes:
        """Reads the request: one message of at most MAX_MESSAGE_BYTES. Raises LocalChannelError if the client
        sends nothing in time, leaves, or sends more."""
        ...

    def account_name(self) -> str:
        """Name of the account running the client, given by the system and never by the client: in the format of
        Users.get_current_username(), e.g. corp.example.com\\alice. Only after receive(). Raises LocalChannelError if
        it can't be found, LocalChannelFatalError if the thread was left running as the client."""
        ...

    def send(self, data: bytes) -> None:
        """Sends the answer, one message, so that the client can still read it once close() is called. Raises
        LocalChannelError if the client is gone or doesn't take it in time."""
        ...

    def close(self) -> None:
        """Ends the connection: called once for each connection accept() returned, whatever happened before"""
        ...
