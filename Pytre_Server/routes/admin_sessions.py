"""
Admin webui routes for the sessions of the client API of every account. List them and revoke the selected ones.
Gated by require_admin_session (see admin_router.py)
"""

import asyncio
from collections import Counter
from dataclasses import dataclass

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse

from Pytre_Core.users import UserField
from Pytre_Server.audit import audit
from Pytre_Server.routes.admin_auth import require_admin_session
from Pytre_Server.server_state import ServerState, client_host, get_server_state
from Pytre_Server.sessions import RevokeReason, Session
from Pytre_Server.templating import templates


REVOKE_REASON_LABELS: dict[RevokeReason, str] = {
    RevokeReason.REUSED: "Refresh token reused",
    RevokeReason.PASSWORD_CHANGED: "Password changed",
    RevokeReason.USER_DISABLED: "Account disabled",
    RevokeReason.USER_DELETED: "Account deleted",
    RevokeReason.USER_RENAMED: "Account renamed",
    RevokeReason.ADMIN: "Revoked by an admin",
}


router = APIRouter(prefix="/sessions")


@dataclass(frozen=True)
class _SessionRow:
    """A session as listed: with the uuid of its account if it still exists, and the counts of the account"""

    session: Session
    user_uuid: str | None  # None once the account was deleted or renamed
    user_display_name: str
    active_count: int
    revoked_count: int

    @property
    def revoked(self) -> bool:
        return self.session.revoked_at is not None

    @property
    def reason(self) -> str:
        reason = self.session.revoked_reason
        return REVOKE_REASON_LABELS.get(reason, str(reason)) if reason else ""


def _session_rows(state: ServerState, sessions: list[Session]) -> list[_SessionRow]:
    """The rows of `sessions`, in their order. Usernames are compared case-insensitively, as by the registry."""
    active = Counter(s.username.casefold() for s in sessions if s.revoked_at is None)
    revoked = Counter(s.username.casefold() for s in sessions if s.revoked_at is not None)

    users = state.app_ctx.users
    uuids: dict[str, str | None] = {}
    display_names: dict[str, str] = {}
    for username in {s.username.casefold() for s in sessions}:
        entry = users.find_entry_by_username(username)
        uuids[username] = str(entry.uuid) if entry is not None else None
        display_names[username] = (getattr(entry, UserField.DISPLAY_NAME.db_key) or "") if entry is not None else ""

    return [
        _SessionRow(s, uuids[key], display_names[key], active[key], revoked[key])
        for s in sessions
        for key in (s.username.casefold(),)
    ]


@router.get("", response_class=HTMLResponse)
async def sessions_list(
    request: Request,
    state: ServerState = Depends(get_server_state),
    msg: str | None = None,
    error: str | None = None,
) -> HTMLResponse:
    sessions = await state.resources.sessions.active_and_revoked_sessions()
    rows = await asyncio.to_thread(_session_rows, state, sessions)

    context = {"rows": rows, "msg": msg, "error": error}
    return templates.TemplateResponse(request, "admin/sessions_list.html", context)


@router.post("/revoke")
async def sessions_revoke(
    request: Request,
    sids: list[str] = Form(default_factory=list),
    state: ServerState = Depends(get_server_state),
    admin_username: str = Depends(require_admin_session),
) -> RedirectResponse:
    """Revokes the selected sessions still active: a session ended meanwhile, or already revoked, is left as is"""
    registry = state.resources.sessions
    selected = set(sids)
    sessions = [s for s in await registry.active_and_revoked_sessions() if s.sid in selected and s.revoked_at is None]

    nb_revoked = 0
    for session in sessions:
        if not await registry.revoke_session(session.sid, RevokeReason.ADMIN):
            continue
        nb_revoked += 1
        msg = f"Session {session.short_id} of {session.username!r} revoked"
        audit("user.session.revoke", client_host(request), msg, actor=admin_username, target=session.username)

    url = f"/admin/sessions?msg={nb_revoked}+session(s)+revoked"
    return RedirectResponse(url=url, status_code=status.HTTP_303_SEE_OTHER)
