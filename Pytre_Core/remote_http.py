"""
What the remotes share about HTTP: the timeout of a short request, the errors they raise, and the reading of the
answers of Pytre_Server.
"""

from typing import Any, Protocol

import httpx2

from Pytre_Core.i18n import N_, translatable_err
from Pytre_Core.remote_protocol import (
    ApiError,
    ApiErrorCode,
)

REQUEST_TIMEOUT = 5  # seconds - timeout for short operations

HTTPS_REQUIRED_MSG = N_("{remote} requires HTTPS: its address must start with https://")  # see https_required_error()


# ------------------------------------------------------------------------------------------
# Exceptions
# ------------------------------------------------------------------------------------------
class RemoteError(Exception):
    """Common base class for all remote exceptions. Raised `from` the error it comes from, if any."""


class RemoteExecutionError(RemoteError):
    """Raised when Pytre_Server reports the execution failed, or doesn't know it anymore"""


class RemoteStopped(RemoteError):
    """Raised when an execution is stopped at the user's request"""


class RemoteInsecureChannelError(RemoteError):
    """Raised when trying to use an insecure channel"""


class RemoteRequestError(RemoteError):
    """Raised when a request can't reach the remote: network error, timeout..."""


class RemoteHTTPStatusError(RemoteError):
    """Raised when the remote answers with an error status (4xx, 5xx)"""


class RemoteAuthError(RemoteHTTPStatusError):
    """Raised on a failed login because of invalid credentials."""


class RemoteSsoRequiredError(RemoteAuthError):
    """Raised when a remote's auth_method is AuthType.OIDC and no refresh token is available/still
    valid - the caller must trigger an interactive browser login (Pytre_Client.sso_login), Remote.login()
    has no way to do this itself. Subclasses RemoteAuthError (not RemoteError directly) so existing
    isinstance(last_error, RemoteAuthError) checks in Pytre_Client keep treating it as an auth problem."""


class RemoteLocalSignInError(RemoteError):
    """Raised when a remote whose auth_method is AuthType.LOCAL can't get a session through the local sign-in channel:
    the server refused the account of this session, or the remote's address isn't this machine. Not a
    RemoteAuthError: no password can help, the client only shows it."""


# ------------------------------------------------------------------------------------------
# HTTP responses
# ------------------------------------------------------------------------------------------
class JsonResponse(Protocol):
    """Minimal surface needed from a Response - only json()"""

    def json(self) -> Any: ...


class AuthenticatedResponse(JsonResponse, Protocol):
    """Minimal surface needed from a Response by get_authenticated()'s callers -
    raise_for_status() + json() (inherited from JsonResponse)."""

    def raise_for_status(self) -> Any: ...


def detail_from_response(response: JsonResponse | None, fallback: str) -> str:
    """Extract detail from response - Pytre_Server always fails with HTTPException(detail="...")"""
    if response is not None:
        try:
            detail = response.json().get("detail")
            if isinstance(detail, str) and detail:
                return detail
        except ValueError, AttributeError:
            pass
    return fallback


def https_required_error(remote_id: str, response: httpx2.Response) -> RemoteInsecureChannelError | None:
    """The error to raise when `response` says the remote requires HTTPS: its 403 with ApiErrorCode.HTTPS_REQUIRED,
    or a redirect of a reverse proxy to an https:// address. None for any other answer."""
    if response.has_redirect_location:
        required = response.headers["location"].lower().startswith("https://")
    elif response.status_code == httpx2.codes.FORBIDDEN:
        try:
            error = ApiError.from_payload(response.json())
        except ValueError:  # not JSON, e.g. a page of a proxy
            error = None
        required = error is not None and error.code is ApiErrorCode.HTTPS_REQUIRED
    else:
        required = False

    if not required:
        return None

    return translatable_err(RemoteInsecureChannelError, HTTPS_REQUIRED_MSG, remote=remote_id)
