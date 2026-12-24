import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import quote

import jwt
from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.middleware.base import RequestResponseEndpoint

from Pytre_Core.context import UserContext
from Pytre_Core.remote_protocol import SsoErrorCode
from Pytre_Core.users import AuthType, User, hash_password
from Pytre_Core.utils import log as _log
from Pytre_Server.audit import audit, shorten, sign_in_failure
from Pytre_Server.auth_token import JWT_ALGORITHM, TokenType, create_token, decode_token
from Pytre_Server.oidc import OidcLoginError, handle_callback, start_login
from Pytre_Server.server_state import (
    PasswordChecksSaturated,
    ServerResources,
    ServerState,
    SsoFlow,
    client_host,
    get_server_state,
)
from Pytre_Server.templating import templates

COOKIE_NAME = "admin_session"

router = APIRouter()


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


SSO_ERROR_MESSAGES: dict[SsoErrorCode, str] = {
    SsoErrorCode.DENIED: "The identity provider refused the sign-in.",
    SsoErrorCode.EXPIRED: "This sign-in link has expired or was already used - please try again.",
    SsoErrorCode.UNAVAILABLE: "SSO sign-in is unavailable for now, try again later, or sign in with your password.",
    SsoErrorCode.FAILED: "The SSO sign-in failed, see the server logs for details.",
    SsoErrorCode.NOT_ADMIN: "This account is not an administrator.",
}


def _sso_error_message(error: str) -> str:
    """Message of the SsoErrorCode `error`, from the login page URL. Nothing for any other value: the page never shows
    a text taken from the URL, which anyone crafting a link could choose."""
    try:
        return SSO_ERROR_MESSAGES[SsoErrorCode(error)]
    except ValueError:
        return ""


def _sso_error_redirect(code: SsoErrorCode) -> RedirectResponse:
    return RedirectResponse(f"/admin/login?error={code}", status_code=status.HTTP_303_SEE_OTHER)


@dataclass
class LoginContext:
    next: str
    no_admin_yet: bool
    show_bootstrap_form: bool
    error: str = ""
    sso_providers: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, str | bool | list[dict[str, str]]]:
        return {
            "next": self.next,
            "no_admin_yet": self.no_admin_yet,
            "show_bootstrap_form": self.show_bootstrap_form,
            "error": self.error,
            "sso_providers": self.sso_providers,
        }


class AdminAuthRequired(Exception):
    """Raised by require_admin_session() when a request must be redirected to /admin/login."""

    def __init__(self, next_path: str) -> None:
        self.next_path = next_path


def admin_auth_required_handler(request: Request, exc: Exception) -> RedirectResponse:
    """Exception handler for AdminAuthRequired, raised by require_admin_session() whenever a protected
    /admin/* route is reached without a valid admin session. Redirects to the login page and deletes
    the cookie - a rejected cookie left in place would make GET /admin/login, which only checks its
    signature/exp, bounce straight back here in an endless redirect loop."""
    assert isinstance(exc, AdminAuthRequired)
    response = RedirectResponse(f"/admin/login?next={quote(exc.next_path)}", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(COOKIE_NAME, path="/admin")
    return response


def is_loopback(request: Request) -> bool:
    """True only for a direct connection from the local machine.
    A request carrying any forwarding header went through a reverse proxy, so request.client.host
    can't prove the caller is local - never considered as a loopback then.
    Limit: a proxy that sets none of these headers can't be detected - it must be configured to send
    X-Forwarded-For/-Proto, and uvicorn must only be reachable through it (see --forwarded-allow-ips)."""

    forwarding_headers = ("x-forwarded-for", "x-forwarded-proto", "x-forwarded-host", "forwarded", "x-real-ip")
    if any(header in request.headers for header in forwarding_headers):
        return False

    return request.client is not None and request.client.host in ("127.0.0.1", "::1")


def _safe_next(next: str) -> str:
    """Only ever redirect to a path within /admin - guards against an open redirect via a
    crafted `next` value (this also incidentally rejects protocol-relative "//evil.com" URLs,
    which don't start with "/admin")."""
    return next if next.startswith("/admin") else "/admin"


def _next_path_for(request: Request) -> str:
    """The path to return to after re-login. Reusing request.url.path is only safe for a GET
    request - a POST-only action route (reload, delete...) would 405 if replayed as a GET
    after login."""
    return request.url.path if request.method == "GET" else "/admin"


def _set_admin_cookie(response: Response, request: Request, token: str, max_age: int) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=max_age,
        path="/admin",
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
    )


def _issue_session_cookie(response: RedirectResponse, request: Request, state: ServerState, username: str) -> None:
    token = create_token(username, state.app_ctx.settings.jwt_secret, TokenType.ADMIN)
    max_age = int(TokenType.ADMIN.lifetime.total_seconds())
    _set_admin_cookie(response, request, token, max_age)


def touch_admin_session(token: str, key: str) -> tuple[str, int]:
    """Re-signs an already-validated admin session token with a fresh `last_activity` claim.
    `iat`/`exp`/`sub`/`type` are carried over unchanged. Returns the new token and the number of
    seconds remaining until its (unchanged) `exp`, so the cookie's max_age stays consistent with
    the real server-side expiration."""
    payload = decode_token(token, key, TokenType.ADMIN)
    payload["last_activity"] = datetime.now(UTC).timestamp()
    new_token = jwt.encode(payload, key, algorithm=JWT_ALGORITHM)
    remaining = int(payload["exp"] - datetime.now(UTC).timestamp())
    return new_token, remaining


def require_admin_session(request: Request, state: ServerState = Depends(get_server_state)) -> str:
    """FastAPI dependency, applied at the router level to every protected /admin/* route.
    Requires a valid admin_session cookie for a user that still exists, is still admin, hasn't had
    its password changed since the token was issued (same revocation check as the API's username_from_token),
    and hasn't been inactive for longer than TokenType.ADMIN.session_timeout."""

    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise AdminAuthRequired(_next_path_for(request))

    try:
        payload = decode_token(token, state.app_ctx.settings.jwt_secret, TokenType.ADMIN)
    except jwt.InvalidTokenError:
        raise AdminAuthRequired(_next_path_for(request)) from None

    username = payload["sub"]
    issued_at = datetime.fromtimestamp(payload["iat"], tz=UTC)
    last_activity = datetime.fromtimestamp(payload.get("last_activity", payload["iat"]), tz=UTC)
    inactivity_max = TokenType.ADMIN.session_timeout

    user = UserContext(state.app_ctx.users, username=username).user
    if (
        not user.exists
        or not user.admin
        or user.auth_type is AuthType.NONE
        or (user.password_changed_at is not None and issued_at < user.password_changed_at)
        or (inactivity_max is not None and (datetime.now(UTC) - last_activity > inactivity_max))
    ):
        reason = ""
        if not user.exists:
            reason = "unknown user"
        elif user.auth_type is AuthType.NONE:
            reason = "disabled user"
        elif not user.admin:
            reason = "user is not an admin"

        if reason:
            log(f"Rejected admin session for '{username}': {reason}", logging.INFO)

        raise AdminAuthRequired(_next_path_for(request))

    request.state.admin_username = user.username
    return user.username


def require_local_connection(request: Request, admin_username: str = Depends(require_admin_session)) -> str:
    """FastAPI dependency for the most sensitive /admin/* routes: on top of a valid admin session, the request must
    come straight from the server itself (see is_loopback), so a stolen session can't be used remotely.
    Returns the admin username. Raises HTTPException(403) otherwise."""
    if not is_loopback(request):
        host = client_host(request)
        path = shorten(request.url.path)
        msg = f"Local-only action refused for admin {admin_username!r} on {path!r}: not a local connection"
        audit("local_action.failed", host, msg, actor=admin_username, target=path, level=logging.WARNING)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only available from the server itself")
    return admin_username


async def admin_session_middleware(request: Request, call_next: RequestResponseEndpoint) -> Response:
    """Registered at the app level (see app.py) - refreshes the admin_session cookie's `last_activity` claim
    on every request that went through require_admin_session successfully, so a session doesn't expire on the
    inactivity timeout. A no-op for every other request."""
    response = await call_next(request)

    admin_username = getattr(request.state, "admin_username", None)
    if admin_username is None:
        return response

    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return response

    state = get_server_state(request)
    new_token, remaining = touch_admin_session(token, state.app_ctx.settings.jwt_secret)
    _set_admin_cookie(response, request, new_token, max_age=remaining)

    return response


# ------------------------------------------------------------------------------------------
# Basic login / logout
# ------------------------------------------------------------------------------------------
@router.get("/login", response_class=HTMLResponse, response_model=None)
def admin_login_form(
    request: Request, state: ServerState = Depends(get_server_state), next: str = "", error: str = ""
) -> HTMLResponse | RedirectResponse:

    token = request.cookies.get(COOKIE_NAME)
    if token:
        try:
            decode_token(token, state.app_ctx.settings.jwt_secret, TokenType.ADMIN)
            return RedirectResponse(_safe_next(next), status_code=status.HTTP_303_SEE_OTHER)
        except jwt.InvalidTokenError:
            pass

    no_admin_yet = not state.app_ctx.users.users_admin_exists()

    providers = state.app_ctx.oidc_providers.get_usable_providers(state.app_ctx.settings.public_base_url)
    sso_providers = [{"uuid": p.uuid, "label": p.label} for p in providers.values()]

    context = LoginContext(
        next=next,
        no_admin_yet=no_admin_yet,
        show_bootstrap_form=no_admin_yet and is_loopback(request),
        error=_sso_error_message(error),
        sso_providers=sso_providers,
    )

    return templates.TemplateResponse(request, "admin/login.html", context.to_dict())


@router.post("/login", response_class=HTMLResponse, response_model=None)
async def admin_login_submit(
    request: Request,
    username: Annotated[str, Form()],
    password: Annotated[str, Form()],
    next: Annotated[str, Form()] = "",
    state: ServerState = Depends(get_server_state),
) -> HTMLResponse | RedirectResponse:
    resources: ServerResources = state.resources
    host = client_host(request)

    if resources.login_throttle.is_throttled(username, host):
        context = {"error": "Too many attempts, try again later", "next": next}
        return templates.TemplateResponse(
            request, "admin/login.html", context, status_code=status.HTTP_429_TOO_MANY_REQUESTS
        )

    user = UserContext(state.app_ctx.users, username=username).user
    is_valid_admin = user.exists and user.auth_type == AuthType.BASIC and user.admin

    try:
        password_ok = await resources.verify_password_capped(password, user.password_hash if is_valid_admin else "")
    except PasswordChecksSaturated:
        context = {"error": "Too many attempts, try again later", "next": next}
        return templates.TemplateResponse(
            request, "admin/login.html", context, status_code=status.HTTP_429_TOO_MANY_REQUESTS
        )

    if not is_valid_admin or not password_ok:
        resources.login_throttle.record_failure(username, host)

        attempted = shorten(username)
        msg = f"Failed admin login attempt for {attempted!r}: {sign_in_failure(user, admin_only=True)}"
        audit("admin.login.failed", host, msg, target=attempted, level=logging.WARNING)

        context = {"error": "Invalid username or password", "next": next}
        return templates.TemplateResponse(
            request, "admin/login.html", context, status_code=status.HTTP_401_UNAUTHORIZED
        )

    resources.login_throttle.record_success(username, host)
    audit("admin.login", host, f"Admin {user.username!r} logged in", actor=user.username, target=user.username)

    response = RedirectResponse(_safe_next(next), status_code=status.HTTP_303_SEE_OTHER)
    _issue_session_cookie(response, request, state, user.username)
    return response


@router.post("/bootstrap", response_class=HTMLResponse, response_model=None)
def admin_bootstrap_submit(
    request: Request,
    username: Annotated[str, Form()],
    password: Annotated[str, Form()],
    confirm_password: Annotated[str, Form()],
    next: Annotated[str, Form()] = "",
    state: ServerState = Depends(get_server_state),
) -> HTMLResponse | RedirectResponse:
    """Creates the first admin account. Both conditions are re-checked here, never trusted from
    what the GET /login page happened to render - this is the only path that can ever create an
    admin account without already being logged in as one."""

    if not is_loopback(request) or state.app_ctx.users.users_admin_exists():
        return RedirectResponse("/admin/login", status_code=status.HTTP_303_SEE_OTHER)

    context = LoginContext(next=next, no_admin_yet=True, show_bootstrap_form=True)

    if password != confirm_password:
        context.error = "Passwords do not match"
        return templates.TemplateResponse(
            request,
            "admin/login.html",
            context.to_dict(),
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    user = User(state.app_ctx.users, detect_user=False)
    user.username = username.strip()
    user.admin = True
    user.auth_type = AuthType.BASIC
    user.password_hash = hash_password(password)

    try:
        user.save()
    except ValueError as e:
        context.error = str(e)
        return templates.TemplateResponse(
            request,
            "admin/login.html",
            context.to_dict(),
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    host = client_host(request)
    msg = f"First admin account {user.username!r} created via bootstrap"
    audit("admin.bootstrap", host, msg, actor=user.username, target=user.username, level=logging.WARNING)

    response = RedirectResponse(_safe_next(next), status_code=status.HTTP_303_SEE_OTHER)
    _issue_session_cookie(response, request, state, user.username)
    return response


def _session_username(request: Request, state: ServerState) -> str | None:
    """Username of the admin session cookie, None without a valid one (absent, expired, forged...)."""
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    try:
        return decode_token(token, state.app_ctx.settings.jwt_secret, TokenType.ADMIN)["sub"]
    except jwt.InvalidTokenError:
        return None


@router.post("/logout")
def admin_logout(request: Request, state: ServerState = Depends(get_server_state)) -> RedirectResponse:
    username = _session_username(request, state)
    if username is not None:
        audit("admin.logout", client_host(request), f"Admin {username!r} logged out", actor=username, target=username)

    response = RedirectResponse("/admin/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(COOKIE_NAME, path="/admin")
    return response


# ------------------------------------------------------------------------------------------
# SSO login (OpenID Connect)
# ------------------------------------------------------------------------------------------
@router.get("/login/sso", response_model=None)
async def admin_login_sso_start(
    state: ServerState = Depends(get_server_state), provider: str = "", next: str = ""
) -> RedirectResponse:
    """Starts an SSO login for the OidcProvider identified by its uuid (never the issuer itself -
    keeps the URL opaque) and redirects the browser to the identity provider."""
    public_base_url = state.app_ctx.settings.public_base_url
    usable_by_uuid = {p.uuid: p for p in state.app_ctx.oidc_providers.get_usable_providers(public_base_url).values()}
    oidc_provider = usable_by_uuid.get(provider)
    if oidc_provider is None:
        return RedirectResponse("/admin/login", status_code=status.HTTP_303_SEE_OTHER)

    try:
        auth_url = await start_login(state.resources, oidc_provider, SsoFlow.ADMIN, _safe_next(next), public_base_url)
    except OidcLoginError as e:
        log(f"SSO sign-in to the web admin could not start ({e.code}): {str(e)!r}", logging.WARNING)
        return _sso_error_redirect(e.code)

    return RedirectResponse(auth_url, status_code=status.HTTP_303_SEE_OTHER)


async def finish_sso_login(
    state: ServerState, state_token: str, code: str, error: str, error_description: str, *, request: Request
) -> RedirectResponse:
    """Completes an SSO login started by admin_login_sso_start(), called by the shared SSO callback route,
    then issues the admin session cookie exactly like POST /admin/login does for a password login.
    `state_token`/`code` come from the identity provider's redirect - `error`/`error_description` instead
    if the user denied consent or the provider itself failed."""

    host = client_host(request)

    if error:
        msg = (
            "SSO sign-in to the web admin refused by the identity provider: "
            f"{error[:100]!r}: {error_description[:1000]!r}"
        )
        audit("admin.sso_login.failed", host, msg)
        return _sso_error_redirect(SsoErrorCode.DENIED)

    try:
        user, next_path = await handle_callback(
            state.resources,
            state.app_ctx.oidc_providers,
            state.app_ctx.users,
            state_token,
            code,
            state.app_ctx.settings.public_base_url,
        )
    except OidcLoginError as e:
        level = logging.INFO if e.code is SsoErrorCode.EXPIRED else logging.WARNING
        msg = f"SSO sign-in to the web admin failed ({e.code}): {str(e)!r}"
        audit("admin.sso_login.failed", host, msg, level=level)
        return _sso_error_redirect(e.code)

    if not user.admin:
        msg = f"SSO sign-in to the web admin refused for {user.username!r}: not an administrator"
        audit("admin.sso_login.failed", host, msg, target=user.username, level=logging.WARNING)
        return _sso_error_redirect(SsoErrorCode.NOT_ADMIN)

    msg = f"Admin {user.username!r} logged in through SSO"
    audit("admin.sso_login", host, msg, actor=user.username, target=user.username)

    response = RedirectResponse(_safe_next(next_path), status_code=status.HTTP_303_SEE_OTHER)
    _issue_session_cookie(response, request, state, user.username)
    return response
