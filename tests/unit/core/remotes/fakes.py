"""
Fakes and helpers shared by the tests of the remotes: answers of Pytre_Server, tokens and remotes files.
"""

import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx2
import jwt

from Pytre_Core.remote_address import RemoteAddress


class FakeResponse:
    """Minimal stand-in for httpx2.Response - only what Remote/RemoteServer actually use."""

    def __init__(
        self,
        json_data=None,
        status_code: int = 200,
        status_error: Exception | None = None,
        headers: dict[str, str] | None = None,
    ):
        self._json_data = json_data
        self.status_code = status_code
        self._status_error = status_error
        self.headers = httpx2.Headers(headers)  # none by default: the server's clock stays unknown

    def raise_for_status(self) -> None:
        if self._status_error is not None:
            raise self._status_error

    def json(self):
        return self._json_data


def status_error(status: int, json_data: dict | None = None, headers: dict | None = None) -> httpx2.HTTPStatusError:
    """The error raise_for_status() raises for `status`, with a real response as httpx gives one"""
    request = httpx2.Request("GET", "http://pytre.example.com/route")
    response = httpx2.Response(status, json=json_data, headers=headers, request=request)
    return httpx2.HTTPStatusError(str(status), request=request, response=response)


def servers_payload(servers: list[dict], user_infos: dict | None = None) -> dict:
    """Builds the {"servers": [...], "user_infos": {...}} shape GET /servers actually returns
    (Remote.refresh_servers() expects this, not a bare list)."""
    return {"servers": servers, "user_infos": user_infos or {}}


def make_token() -> str:
    """A well-formed JWT string, comfortably far from expiry (well outside
    _token_is_valid()'s near-expiry margin) - enough to make RemoteAddress._token_is_valid()
    treat it as present/well-formed/valid, regardless of its actual content (the client never
    verifies its own token's signature)."""
    payload = {"sub": "alice", "exp": datetime.now(timezone.utc) + timedelta(minutes=30)}
    return jwt.encode(payload, "test-secret-at-least-32-bytes-long", algorithm="HS256")


def make_expired_token() -> str:
    """A well-formed but already-expired JWT - used to confirm _token_is_valid() actually
    checks expiry (regression: verify_signature=False silently disables PyJWT's own expiry
    check too, _token_is_valid() compares exp itself)."""
    payload = {"sub": "alice", "exp": datetime.now(timezone.utc) - timedelta(minutes=5)}
    return jwt.encode(payload, "test-secret-at-least-32-bytes-long", algorithm="HS256")


def make_soon_to_expire_token() -> str:
    """A well-formed JWT that hasn't technically expired yet, but expires within
    _token_is_valid()'s default 5-second margin - used to confirm the token is treated as
    invalid well before it actually expires, not just at the exact expiry instant."""
    payload = {"sub": "alice", "exp": datetime.now(timezone.utc) + timedelta(seconds=2)}
    return jwt.encode(payload, "test-secret-at-least-32-bytes-long", algorithm="HS256")


def write_remotes_file(path, addresses: list[RemoteAddress]) -> None:
    """Writes a remotes json file in the same shape Remotes.save_remotes() produces -
    keyed by uuid, uuid itself excluded from each value."""
    data = {a.uuid: {k: v for k, v in a.to_dict().items() if k != "uuid"} for a in addresses}
    path.write_text(json.dumps(data), encoding="utf-8")


def read_remotes_file(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def token_expiring_in(delta: timedelta) -> str:
    payload = {"sub": "alice", "exp": datetime.now(timezone.utc) + delta}
    return jwt.encode(payload, "test-secret-at-least-32-bytes-long", algorithm="HS256")


def date_header(server_ahead: timedelta) -> dict[str, str]:
    """Date header of an answer of a server whose clock is `server_ahead` of this computer's (behind if negative)"""
    return {"date": format_datetime(datetime.now(timezone.utc) + server_ahead, usegmt=True)}


HTTPS_REQUIRED = {"detail": "This server requires HTTPS", "code": "https_required"}


def http_answer(
    status: int, json_data: dict | None = None, headers: dict | None = None, text: str = ""
) -> httpx2.Response:
    request = httpx2.Request("GET", "http://pytre.example.com/servers")
    if json_data is not None:
        return httpx2.Response(status, json=json_data, headers=headers, request=request)
    return httpx2.Response(status, text=text, headers=headers, request=request)


def refused_over_plain_http(**_kwargs) -> FakeResponse:
    return FakeResponse(status_code=403, status_error=status_error(403, HTTPS_REQUIRED))
