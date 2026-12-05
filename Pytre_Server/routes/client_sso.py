"""
Server-side routes for mediated-mode SSO login: the desktop client opens the system browser here,
the browser completes a normal OIDC login via the existing relying-party flow (Pytre_Server/oidc.py,
shared with the admin webui), and is redirected back to a loopback listener the client itself started -
never to an admin-configured URL, since the target varies per client instance/port.

Only one usable OIDC provider is supported for this flow - the client has no way to pick one
(see sso_start()'s own check, and GET /auth-methods in client_auth.py).
"""

import json
import logging
from urllib.parse import quote_plus

from authlib.oauth2.rfc7636 import create_s256_code_challenge
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel

from Pytre_Core.remote_protocol import SsoErrorCode
from Pytre_Core.utils import log as _log

from Pytre_Server.audit import audit
from Pytre_Server.oidc import OidcLoginError, handle_callback, start_login
from Pytre_Server.routes.client_auth import session_tokens
from Pytre_Server.server_state import ServerState, SsoFlow, client_host, get_server_state


router = APIRouter(prefix="/login/sso")

LOGIN_FAILED_HTML = "<html><body>Login failed or expired - you may close this window and try again.</body></html>"


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


def _build_loopback_redirect_uri(port: int) -> str:
    """The only client-controlled input to this URL is `port` (validated as 1-65535 by FastAPI's
    Query(...) before this ever runs) - scheme, host and path are always literals, so there's no
    URL to parse/validate: a forged port can at most redirect to a different port on 127.0.0.1,
    never off this machine."""
    return f"http://127.0.0.1:{port}/"


def _encode_bridge(redirect_uri: str, client_state: str, code_challenge: str) -> str:
    return json.dumps({"redirect_uri": redirect_uri, "state": client_state, "code_challenge": code_challenge})


def _decode_bridge(next_path: str) -> dict[str, str] | None:
    """Defensive parse of what _encode_bridge() produced - None on anything malformed, since a
    pending entry's next_path is opaque storage from oidc.py's point of view, never validated there."""
    try:
        bridge = json.loads(next_path)
    except ValueError:
        return None

    if not isinstance(bridge, dict):
        return None
    if not all(isinstance(bridge.get(key), str) for key in ("redirect_uri", "state", "code_challenge")):
        return None

    return bridge


def _error_redirect(redirect_uri: str, client_state: str, code: SsoErrorCode) -> RedirectResponse:
    """Bounces back to the client's loopback listener with the code of the failure, never a message: see
    SsoErrorCode."""
    url = f"{redirect_uri}?error={code}&state={quote_plus(client_state)}"
    return RedirectResponse(url, status_code=303)


class SsoTokenRequest(BaseModel):
    code: str
    code_verifier: str


class SsoTokenResponse(BaseModel):
    refresh_token: str
    access_token: str


@router.get("/start", response_model=None)
async def sso_start(
    state: ServerState = Depends(get_server_state),
    port: int = Query(..., ge=1, le=65535),
    client_state: str = Query(..., alias="state", min_length=16, max_length=256),
    code_challenge: str = Query(..., min_length=43, max_length=128),
) -> RedirectResponse:
    """The client opens its browser here after starting its own loopback listener on `port`."""
    redirect_uri = _build_loopback_redirect_uri(port)

    public_base_url = state.app_ctx.settings.public_base_url
    usable = list(state.app_ctx.oidc_providers.get_usable_providers(public_base_url).values())
    if len(usable) != 1:
        msg = (
            f"Client SSO sign-in refused: {len(usable)} usable identity providers, it needs exactly one "
            "and the server's public base URL in the settings"
        )
        log(msg, logging.WARNING)
        return _error_redirect(redirect_uri, client_state, SsoErrorCode.UNAVAILABLE)
    provider = usable[0]

    bridge = _encode_bridge(redirect_uri, client_state, code_challenge)

    try:
        auth_url = await start_login(state.resources, provider, SsoFlow.CLIENT, bridge, public_base_url)
    except OidcLoginError as e:
        log(f"Client SSO sign-in could not start ({e.code}): {str(e)!r}", logging.WARNING)
        return _error_redirect(redirect_uri, client_state, e.code)

    return RedirectResponse(auth_url, status_code=303)


async def finish_sso_login(
    state: ServerState,
    state_token: str,
    code: str,
    error: str,
    error_description: str,
    *,
    request: Request,
    next_path: str,
) -> RedirectResponse | HTMLResponse:
    """Completes an SSO login started by sso_start(), called by the shared SSO callback route, then bridges
    back to the client's loopback listener with a short-lived, single-use code (never the IdP's own tokens)
    for it to exchange via POST /login/sso/token. `next_path` is the pending login's, holding the bridge."""

    bridge = _decode_bridge(next_path)
    if bridge is None:
        return HTMLResponse(LOGIN_FAILED_HTML)  # no redirect_uri to safely bounce back to

    host = client_host(request)

    if error:
        msg = f"Client SSO sign-in refused by the identity provider: {error[:100]!r}: {error_description[:1000]!r}"
        audit("client.sso_login.failed", host, msg)
        return _error_redirect(bridge["redirect_uri"], bridge["state"], SsoErrorCode.DENIED)

    try:
        user, _next_path = await handle_callback(
            state.resources,
            state.app_ctx.oidc_providers,
            state.app_ctx.users,
            state_token,
            code,
            state.app_ctx.settings.public_base_url,
        )
    except OidcLoginError as e:
        level = logging.INFO if e.code is SsoErrorCode.EXPIRED else logging.WARNING
        audit("client.sso_login.failed", host, f"Client SSO sign-in failed ({e.code}): {str(e)!r}", level=level)
        return _error_redirect(bridge["redirect_uri"], bridge["state"], e.code)

    # unlike the admin webui, no admin-only check here - any AuthType.OIDC user link_user() accepts can sign in
    client_code = state.resources.client_code_start_pending(user.username, bridge["code_challenge"])
    url = f"{bridge['redirect_uri']}?code={quote_plus(client_code)}&state={quote_plus(bridge['state'])}"
    return RedirectResponse(url, status_code=status.HTTP_303_SEE_OTHER)


@router.post("/token")
async def sso_token(
    request: SsoTokenRequest, http_request: Request, state: ServerState = Depends(get_server_state)
) -> SsoTokenResponse:
    """The client's last step: exchanges the one-time code from the loopback redirect, plus its own PKCE verifier,
    for the token pair of a new session - each /refresh then swaps its refresh token, see client_auth.refresh()."""

    pending = state.resources.client_code_pop_pending(request.code)
    if pending is None or create_s256_code_challenge(request.code_verifier) != pending.code_challenge:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired code")

    host = client_host(http_request)
    session, jti = await state.resources.sessions.register_session(pending.username, host or "")

    msg = f"User {pending.username!r} logged in through SSO"
    audit("client.sso_login", host, msg, actor=pending.username, target=pending.username)

    refresh_token, access_token = session_tokens(state, session, jti)
    return SsoTokenResponse(refresh_token=refresh_token, access_token=access_token)
