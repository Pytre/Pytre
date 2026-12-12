"""Authentication of the client: sign-in by password, renewal of the tokens, change of password and the sign-in
methods offered. Also the verification of the access token, a dependency of every other client route."""

import asyncio
import logging
from datetime import datetime, timezone

import jwt
from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel

from Pytre_Core.context import UserContext
from Pytre_Core.users import AuthType, hash_password
from Pytre_Core.utils import log as _log

from Pytre_Server.audit import audit, shorten, sign_in_failure
from Pytre_Server.auth_token import create_token, TokenType, decode_token
from Pytre_Server.oidc import OidcReverifyError, verify_still_active
from Pytre_Server.routes.admin_auth import is_loopback
from Pytre_Server.server_state import (
    PasswordChecksSaturated,
    ServerResources,
    ServerState,
    client_host,
    get_server_state,
)
from Pytre_Server.sessions import RevokeReason, Rotation, Session


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


router = APIRouter()


# ------------------------------------------------------------------------------------------
# Requests and responses
# ------------------------------------------------------------------------------------------
class AuthMethodsResponse(BaseModel):
    sso_enabled: bool


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    refresh_token: str
    access_token: str


class RefreshRequest(BaseModel):
    refresh_token: str


class RefreshResponse(BaseModel):
    access_token: str
    refresh_token: str


class ChangePasswordRequest(BaseModel):
    new_password: str


class ChangePasswordResponse(BaseModel):
    refresh_token: str
    access_token: str


# ------------------------------------------------------------------------------------------
# Tokens: created for a session or a job, verified with their session
# ------------------------------------------------------------------------------------------
def session_tokens(state: ServerState, session: Session, jti: str) -> tuple[str, str]:
    """Refresh and access tokens of `session`, its refresh token carrying `jti`: neither outlives the session"""
    key = state.app_ctx.settings.jwt_secret
    refresh_token = create_token(session.username, key, TokenType.REFRESH, sid=session.sid, jti=jti, ends=session.ends)
    access_token = create_token(session.username, key, TokenType.ACCESS, sid=session.sid, ends=session.ends)
    return refresh_token, access_token


def payload_from_token(token: str, token_type: TokenType, state: ServerState, request: Request) -> dict:
    """Verifies the token and returns its claims. 401 on any failure: invalid/expired token, a session no longer
    active (revoked, ended), a token issued before the user's password was last changed (see User.password_hash
    setter), or the token of a Local account sent from another machine than the server (`request`, see
    is_loopback())."""
    http_error = status.HTTP_401_UNAUTHORIZED
    unauthorized = HTTPException(status_code=http_error, detail=f"Invalid or expired {token_type.claim.lower()} token")

    try:
        payload = decode_token(token, state.app_ctx.settings.jwt_secret, token_type)
    except jwt.InvalidTokenError as e:
        raise unauthorized from e

    if not state.resources.sessions.is_session_active(payload["sid"]):
        raise unauthorized

    username = payload["sub"]
    issued_at = datetime.fromtimestamp(payload["iat"], tz=timezone.utc)

    user = UserContext(state.app_ctx.users, username=username).user

    if not user.exists or user.auth_type is AuthType.NONE:
        reason = "unknown user" if not user.exists else "disabled user"
        log(f"Rejected {token_type.claim.lower()} token for '{username}': {reason}", logging.INFO)
        raise unauthorized
    if user.auth_type is AuthType.LOCAL and not is_loopback(request):
        msg = f"Rejected {token_type.claim.lower()} token for '{username}': Local account, sent from another machine"
        log(msg, logging.WARNING)
        raise unauthorized
    if user.password_changed_at is not None and issued_at < user.password_changed_at:
        raise unauthorized

    return payload


def username_from_token(token: str, token_type: TokenType, state: ServerState, request: Request) -> str:
    """Verifies the token, see payload_from_token(), and returns its username"""
    return payload_from_token(token, token_type, state, request)["sub"]


# ------------------------------------------------------------------------------------------
# FastAPI dependencies: the token of the Authorization header
# ------------------------------------------------------------------------------------------
def bearer_token(authorization: str | None) -> str:
    """The token of an Authorization header. 401 if there's none, or it isn't a Bearer one."""
    if not authorization or not authorization.startswith("Bearer "):
        http_error = status.HTTP_401_UNAUTHORIZED
        raise HTTPException(status_code=http_error, detail="Missing or invalid Authorization header")

    return authorization.removeprefix("Bearer ")


def require_access_token(
    request: Request, state: ServerState = Depends(get_server_state), authorization: str | None = Header(None)
) -> str:
    """FastAPI dependency: verifies the access token of the Authorization header, see payload_from_token(), and
    returns its username"""
    return username_from_token(bearer_token(authorization), TokenType.ACCESS, state, request)


def require_access_claims(
    request: Request, state: ServerState = Depends(get_server_state), authorization: str | None = Header(None)
) -> dict:
    """FastAPI dependency: as require_access_token(), but returns every claim of the token, e.g. its session to tie a
    job token to, see client_jobs.create_job()"""
    return payload_from_token(bearer_token(authorization), TokenType.ACCESS, state, request)


def require_job_token(
    job_id: str,
    request: Request,
    state: ServerState = Depends(get_server_state),
    authorization: str | None = Header(None),
) -> str:
    """FastAPI dependency of the routes of one job, see client_jobs.py: verifies the job token of the Authorization
    header, given by POST /jobs, and returns its username. 401 if it isn't the token of the job `job_id`, taken from
    the URL of the route."""
    payload = payload_from_token(bearer_token(authorization), TokenType.JOB, state, request)
    if payload["job"] != job_id:
        http_error = status.HTTP_401_UNAUTHORIZED
        raise HTTPException(status_code=http_error, detail="Invalid or expired job token")

    return payload["sub"]


def job_token(state: ServerState, access_claims: dict, job_id: str) -> str:
    """Token of the routes of the job `job_id`, started with the access token of `access_claims`: tied to the same
    session, so revoking or ending the session cuts the job off too"""
    key = state.app_ctx.settings.jwt_secret
    return create_token(access_claims["sub"], key, TokenType.JOB, sid=access_claims["sid"], job=job_id)


# ------------------------------------------------------------------------------------------
# Routes
# ------------------------------------------------------------------------------------------
@router.get("/auth-methods")
async def auth_methods(state: ServerState = Depends(get_server_state)) -> AuthMethodsResponse:
    """Lets the client know whether a single usable OIDC provider is configured, so its remote
    config UI can offer SSO as a login method - no provider identification needed, the client
    never picks one (see /login/sso/start)."""
    usable = state.app_ctx.oidc_providers.get_usable_providers(state.app_ctx.settings.public_base_url)
    return AuthMethodsResponse(sso_enabled=len(usable) == 1)


@router.post("/login")
async def login(
    request: LoginRequest, http_request: Request, state: ServerState = Depends(get_server_state)
) -> LoginResponse:
    """Authenticate with a username/password, return a token usable as a Bearer token on refresh route.
    Always the same generic error on failure - don't reveal whether the username exists,
    to avoid account enumeration (by response content or timing).
    Failed logins are throttled per username and per client address, the latter shared with /admin/login.
    The password check runs in a worker thread so the event loop stays free, and is capped server-wide: 429 when no
    check slot is freed in time."""
    resources: ServerResources = state.resources
    host = client_host(http_request)

    if resources.login_throttle.is_throttled(request.username, host):
        http_error = status.HTTP_429_TOO_MANY_REQUESTS
        raise HTTPException(status_code=http_error, detail="Too many attempts, try again later")

    user = UserContext(state.app_ctx.users, username=request.username).user
    is_basic_existing_user = user.exists and user.auth_type == AuthType.BASIC
    password_hash = user.password_hash if is_basic_existing_user else ""

    try:
        password_ok = await resources.verify_password_capped(request.password, password_hash)
    except PasswordChecksSaturated:
        http_error = status.HTTP_429_TOO_MANY_REQUESTS
        raise HTTPException(status_code=http_error, detail="Too many attempts, try again later")

    if not is_basic_existing_user or not password_ok:
        resources.login_throttle.record_failure(request.username, host)

        attempted = shorten(request.username)
        reason = sign_in_failure(user)
        audit("client.login.failed", host, f"Failed login attempt for {attempted!r}: {reason}", target=attempted)

        http_error = status.HTTP_401_UNAUTHORIZED
        raise HTTPException(status_code=http_error, detail="Invalid username or password")

    resources.login_throttle.record_success(request.username, host)
    session, jti = await resources.sessions.register_session(user.username, host or "")
    audit("client.login", host, f"User {user.username!r} logged in", actor=user.username, target=user.username)

    refresh_token, access_token = session_tokens(state, session, jti)
    return LoginResponse(refresh_token=refresh_token, access_token=access_token)


@router.post("/refresh")
async def refresh(
    request: RefreshRequest, http_request: Request, state: ServerState = Depends(get_server_state)
) -> RefreshResponse:
    """Swaps a refresh token for a new one and an access token, see SessionRegistry.rotate_session(): a refresh token
    used once already revokes its session. For an OIDC user, the IdP periodically re-confirms the account is still
    active (throttled): each time it does, the session is pushed back, so that its length follows the IdP's policy.
    A valid refresh token keeps the client address known to the account, see LoginThrottle.remember_address()."""

    host = client_host(http_request)
    payload = payload_from_token(request.refresh_token, TokenType.REFRESH, state, http_request)
    username = payload["sub"]

    user = UserContext(state.app_ctx.users, username=username).user
    verified = False
    if user.auth_type is AuthType.OIDC:
        try:
            verified = await verify_still_active(state.resources, state.app_ctx.oidc_providers, user)
        except OidcReverifyError as e:
            log(f"Rejected refresh token for '{username}': {e}", logging.INFO)
            http_error = status.HTTP_401_UNAUTHORIZED
            raise HTTPException(status_code=http_error, detail="Invalid or expired refresh token") from e

    result = await state.resources.sessions.rotate_session(
        payload["sid"], username, payload["jti"], host or "", extend=verified
    )
    if result.outcome is Rotation.REUSED and result.session is not None:
        msg = f"Session {result.session.short_id} of {username!r} revoked: a refresh token was used again"
        audit("client.session.reused", host, msg, actor=username, target=username, level=logging.WARNING)
    if result.outcome is not Rotation.ROTATED or result.session is None:
        http_error = status.HTTP_401_UNAUTHORIZED
        raise HTTPException(status_code=http_error, detail="Invalid or expired refresh token")

    state.resources.login_throttle.remember_address(username, host)

    refresh_token, access_token = session_tokens(state, result.session, result.jti)
    return RefreshResponse(access_token=access_token, refresh_token=refresh_token)


@router.post("/change-password")
async def change_password(
    request: ChangePasswordRequest,
    http_request: Request,
    username: str = Depends(require_access_token),
    state: ServerState = Depends(get_server_state),
) -> ChangePasswordResponse:
    """Self-service password change. Returns a fresh token immediately: the one used
    to authenticate this call becomes invalid after new password_hash is set."""

    user = UserContext(state.app_ctx.users, username=username).user
    if user.auth_type is not AuthType.BASIC:
        http_error = status.HTTP_403_FORBIDDEN
        raise HTTPException(status_code=http_error, detail=f"A {user.auth_type} account has no password to change")

    user.password_hash = await asyncio.to_thread(hash_password, request.new_password)
    await asyncio.to_thread(user.save)

    host = client_host(http_request)
    sessions = state.resources.sessions
    session, jti = await sessions.register_session(username, host or "")
    await sessions.revoke_user_sessions(username, RevokeReason.PASSWORD_CHANGED, keep=session.sid)

    audit("client.password_change", host, f"User {username!r} changed their password", actor=username, target=username)

    refresh_token, access_token = session_tokens(state, session, jti)
    return ChangePasswordResponse(refresh_token=refresh_token, access_token=access_token)
