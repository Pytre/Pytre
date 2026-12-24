"""
Admin webui routes for managing Users - list, create, edit, delete, bulk group
assignment, custom attribute management, and CSV import/export.
Gated by require_admin_session (see admin_routes.py)
"""

import asyncio
import logging
import os
import tempfile
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile, status
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.datastructures import FormData

from Pytre_Core.users import AuthType, OidcLink, User, UserField, hash_password
from Pytre_Core.utils import log as _log
from Pytre_Server.audit import AuditedRecords, audit, shorten
from Pytre_Server.query_logs_reader import QueryLogsUnavailable, last_run_by_user, start_to_timestamp
from Pytre_Server.routes.admin_auth import is_loopback, require_admin_session
from Pytre_Server.server_state import ServerState, client_host, get_server_state
from Pytre_Server.sessions import RevokeReason, Session
from Pytre_Server.templating import templates

USERS_AUDIT = AuditedRecords(
    "user",
    "User",
    "username",
    User.AUDIT_SECRETS,
    warns=lambda before, after: after["admin"] and not (before or {}).get("admin"),  # an account becoming admin
)


router = APIRouter(prefix="/users")


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


class UserForm(BaseModel):
    username: str
    display_name: str = ""
    admin: bool = False
    auth_type: str
    password: str = ""
    groups: list[str] = Field(default_factory=list)
    no_all_group: bool = False
    sso_login: str | None = None  # None: not in the form (no provider registered), left as is

    async def apply_to(self, user: User, attribs_cust: dict[str, str]) -> None:
        """Copies the submitted values onto `user`.
        Async because if a password is submitted it needs to be hashed (Argon2, deliberately slow) in a
        worker thread, so the event loop stays free. `attribs_cust` are the custom attributes, read by
        the caller from the raw form since their names are only known at runtime - they are merged into
        the user's, the others are kept."""
        user.username = self.username.strip()
        user.display_name = self.display_name.strip()
        user.admin = self.admin
        user.auth_type = AuthType.from_value(self.auth_type) or AuthType.NONE
        if self.password:
            user.password_hash = await asyncio.to_thread(hash_password, self.password)
        user.groups = self.groups
        user.no_all_group = self.no_all_group
        if self.sso_login is not None:
            user.sso_login = self.sso_login.strip()  # left empty, an OIDC account gets its Id (User.save())
        user.attribs_cust.update(attribs_cust)


def _form_context(state: ServerState, user: User, sessions: list[Session] | None = None) -> dict:
    return {
        "user": user,
        "all_groups": sorted(state.app_ctx.users.groups),
        "all_attribs": sorted(state.app_ctx.users.get_cust_attribs_list()),
        "auth_types": list(AuthType),
        "oidc_providers": sorted(state.app_ctx.oidc_providers.get_all_providers().values(), key=lambda p: p.label),
        "sessions": sessions,  # not shown if None
    }


def _apply_oidc_link(user: User, form_data: FormData) -> None:
    """Applies the submitted provider of the user's OIDC link, and its unlinking - read directly from the raw form.
    No provider -> no link. Another provider -> a fresh link, set on the first login through it. The sub is never
    submitted: set on the first login, it is only removed by unlinking. Without OIDC section in the form (no
    provider registered) the link is left as is."""

    if "oidc_issuer" not in form_data:
        return

    if form_data.get("oidc_unlink") == "1":
        user.sso_unlink()

    issuer = str(form_data.get("oidc_issuer", "")).strip()
    if not issuer:
        user.oidc_link = None
    elif user.oidc_link is None or user.oidc_link.issuer != issuer:
        user.oidc_link = OidcLink(issuer=issuer, sub="")


async def _save_user(
    request: Request,
    state: ServerState,
    user: User,
    user_form: UserForm,
    admin_username: str,
) -> HTMLResponse | RedirectResponse:
    """Applies submitted form values onto `user` and saves it. Shared by create and edit -
    `user` is either a blank new User or one just loaded via find_user_by_uuid()."""
    # dynamic custom-attribute fields aren't declared as individual Form(...) params since the
    # set of names is only known at runtime - read directly from the raw form data instead
    form_data = await request.form()
    attribs_cust = {
        name: str(form_data.get(f"attrib__{name}", "")).strip() for name in state.app_ctx.users.get_cust_attribs_list()
    }

    before = user.audit_fields() if user.exists else None

    # update user with form submitted values
    await user_form.apply_to(user, attribs_cust)

    saved_uuid = user.uuid
    try:
        _apply_oidc_link(user, form_data)
        await asyncio.to_thread(user.save)
    except (ValueError, OSError) as e:
        user.uuid = saved_uuid  # a failed creation must be displayed as "new" (its entry was discarded)
        context = _form_context(state, user)
        context["error"] = str(e)
        return templates.TemplateResponse(request, "admin/user_form.html", context)

    after = user.audit_fields()
    USERS_AUDIT.log_change(client_host(request), admin_username, before, after)
    await _revoke_changed_account(state, before, after)

    return RedirectResponse(url="/admin/users?msg=User+saved", status_code=status.HTTP_303_SEE_OTHER)


async def _revoke_changed_account(state: ServerState, before: dict | None, after: dict) -> None:
    """Revokes the sessions of the client API an account change ends, from its audit fields before and after
    (User.audit_fields()): renamed (under its former name), disabled, signing in another way, or given another
    password. A new account has no session to end."""
    if before is None:
        return

    sessions = state.resources.sessions
    username = str(after["username"])
    former_username = str(before["username"])

    if former_username.casefold() != username.casefold():
        await sessions.revoke_user_sessions(former_username, RevokeReason.USER_RENAMED)

    if after["auth_type"] == str(AuthType.NONE):
        await sessions.revoke_user_sessions(username, RevokeReason.USER_DISABLED)
    elif after["auth_type"] != before["auth_type"]:
        await sessions.revoke_user_sessions(username, RevokeReason.AUTH_CHANGED)
    elif after["password"] != before["password"]:
        await sessions.revoke_user_sessions(username, RevokeReason.PASSWORD_CHANGED)


# ------------------------------------------------------------------------------------------
# Obtain list
# ------------------------------------------------------------------------------------------
@router.get("", response_class=HTMLResponse)
def users_list(
    request: Request,
    state: ServerState = Depends(get_server_state),
    msg: str | None = None,
    error: str | None = None,
) -> HTMLResponse:

    try:
        users = state.app_ctx.users.get_all_users(reload=True)
    except Exception as e:
        users = state.app_ctx.users.get_all_users(reload=False)
        msg = None
        error = f"Load failed: {e}"

    context = {
        "users": users,
        "attribs": sorted(state.app_ctx.users.attribs_cust),
        "provider_labels": {
            issuer: provider.label for issuer, provider in state.app_ctx.oidc_providers.get_all_providers().items()
        },
        "last_runs": _last_runs(state),
        "is_local": is_loopback(request),  # only to choose what message the export confirmation should show
        "msg": msg,
        "error": error,
    }
    return templates.TemplateResponse(request, "admin/users_list.html", context)


@router.post("/reload", response_class=RedirectResponse)
def users_reload() -> RedirectResponse:
    return RedirectResponse(url="/admin/users?msg=Users+reloaded", status_code=status.HTTP_303_SEE_OTHER)


def _last_runs(state: ServerState) -> dict[str, int | None] | None:
    """Username -> epoch of the user's last execution. None when query logs are disabled or can't be read, the list
    is then shown without that column."""
    if state.resources.execution_logs is None:
        return None

    try:
        last_runs = last_run_by_user(state.resources.execution_logs.db_uri)
    except QueryLogsUnavailable as e:
        log(f"Users last executions not shown, query logs unavailable: {e}", logging.DEBUG)
        return None

    return {username: start_to_timestamp(start) for username, start in last_runs.items()}


# ------------------------------------------------------------------------------------------
# Create / edit (shared form + save logic)
# ------------------------------------------------------------------------------------------
@router.get("/new", response_class=HTMLResponse)
def user_new_form(request: Request, state: ServerState = Depends(get_server_state)) -> HTMLResponse:
    user = User(state.app_ctx.users, detect_user=False)
    return templates.TemplateResponse(request, "admin/user_form.html", _form_context(state, user))


@router.post("/new", response_class=HTMLResponse, response_model=None)
async def user_new_submit(
    request: Request,
    user_form: Annotated[UserForm, Form()],
    state: ServerState = Depends(get_server_state),
    admin_username: str = Depends(require_admin_session),
) -> HTMLResponse | RedirectResponse:
    user = User(state.app_ctx.users, detect_user=False)
    return await _save_user(request, state, user, user_form, admin_username)


@router.get("/{uuid}/edit", response_class=HTMLResponse, response_model=None)
async def user_edit_form(
    uuid: str,
    request: Request,
    msg: str = "",
    error: str = "",
    state: ServerState = Depends(get_server_state),
) -> HTMLResponse | RedirectResponse:
    user = await asyncio.to_thread(state.app_ctx.users.find_user_by_uuid, uuid)
    if user is None:
        return RedirectResponse(url="/admin/users?error=User+not+found", status_code=status.HTTP_303_SEE_OTHER)

    sessions = await state.resources.sessions.user_active_sessions(user.username)
    context = _form_context(state, user, sessions) | {"msg": msg, "error": error}
    return templates.TemplateResponse(request, "admin/user_form.html", context)


@router.post("/{uuid}/edit", response_class=HTMLResponse, response_model=None)
async def user_edit_submit(
    uuid: str,
    request: Request,
    user_form: Annotated[UserForm, Form()],
    state: ServerState = Depends(get_server_state),
    admin_username: str = Depends(require_admin_session),
) -> HTMLResponse | RedirectResponse:
    user = state.app_ctx.users.find_user_by_uuid(uuid)
    if user is None:
        return RedirectResponse(url="/admin/users?error=User+not+found", status_code=status.HTTP_303_SEE_OTHER)
    return await _save_user(request, state, user, user_form, admin_username)


# ------------------------------------------------------------------------------------------
# Delete
# ------------------------------------------------------------------------------------------
@router.post("/{uuid}/delete")
async def user_delete(
    uuid: str,
    request: Request,
    state: ServerState = Depends(get_server_state),
    admin_username: str = Depends(require_admin_session),
) -> RedirectResponse:
    user = await asyncio.to_thread(state.app_ctx.users.find_user_by_uuid, uuid)
    if user is None:
        return RedirectResponse(url="/admin/users?error=User+not+found", status_code=status.HTTP_303_SEE_OTHER)

    before = user.audit_fields()

    try:
        await asyncio.to_thread(user.delete)
    except LookupError as e:
        return RedirectResponse(url=f"/admin/users?error={e}", status_code=status.HTTP_303_SEE_OTHER)

    USERS_AUDIT.log_change(client_host(request), admin_username, before, None)
    await state.resources.sessions.revoke_user_sessions(user.username, RevokeReason.USER_DELETED)

    return RedirectResponse(url="/admin/users?msg=User+deleted", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/delete")
async def users_delete_bulk(
    request: Request,
    uuids: Annotated[list[str], Form(default_factory=list)],
    state: ServerState = Depends(get_server_state),
    admin_username: str = Depends(require_admin_session),
) -> RedirectResponse:
    nb_ok = 0
    nb_errors = 0
    for uuid in uuids:
        user = await asyncio.to_thread(state.app_ctx.users.find_user_by_uuid, uuid)
        if user is None:
            nb_errors += 1
            continue
        try:
            before = user.audit_fields()
            await asyncio.to_thread(user.delete)
            USERS_AUDIT.log_change(client_host(request), admin_username, before, None)
            await state.resources.sessions.revoke_user_sessions(user.username, RevokeReason.USER_DELETED)
            nb_ok += 1
        except LookupError:
            nb_errors += 1

    msg = f"{nb_ok}+user(s)+deleted" + (f",+{nb_errors}+error(s)" if nb_errors else "")
    return RedirectResponse(url=f"/admin/users?msg={msg}", status_code=status.HTTP_303_SEE_OTHER)


# ------------------------------------------------------------------------------------------
# Sessions of the client API
# ------------------------------------------------------------------------------------------
@router.post("/{uuid}/sessions/{sid}/revoke")
async def user_session_revoke(
    uuid: str,
    sid: str,
    request: Request,
    state: ServerState = Depends(get_server_state),
    admin_username: str = Depends(require_admin_session),
) -> RedirectResponse:
    """Revokes one session of the user: the client on it must sign in again"""
    user = await asyncio.to_thread(state.app_ctx.users.find_user_by_uuid, uuid)
    if user is None:
        return RedirectResponse(url="/admin/users?error=User+not+found", status_code=status.HTTP_303_SEE_OTHER)

    sessions = state.resources.sessions
    session = next((s for s in await sessions.user_active_sessions(user.username) if s.sid == sid), None)
    if session is None or not await sessions.revoke_session(sid, RevokeReason.ADMIN):
        url = f"/admin/users/{user.uuid}/edit?error=Session+no+longer+active"
        return RedirectResponse(url=url, status_code=status.HTTP_303_SEE_OTHER)

    msg = f"Session {session.short_id} of {user.username!r} revoked by admin {admin_username!r}"
    audit("user.session.revoke", client_host(request), msg, actor=admin_username, target=user.username)

    url = f"/admin/users/{user.uuid}/edit?msg=Session+revoked"
    return RedirectResponse(url=url, status_code=status.HTTP_303_SEE_OTHER)


@router.post("/{uuid}/sessions/revoke")
async def user_sessions_revoke(
    uuid: str,
    request: Request,
    state: ServerState = Depends(get_server_state),
    admin_username: str = Depends(require_admin_session),
) -> RedirectResponse:
    """Revokes every session of the user: each client of the account must sign in again"""
    user = await asyncio.to_thread(state.app_ctx.users.find_user_by_uuid, uuid)
    if user is None:
        return RedirectResponse(url="/admin/users?error=User+not+found", status_code=status.HTTP_303_SEE_OTHER)

    sids = await state.resources.sessions.revoke_user_sessions(user.username, RevokeReason.ADMIN)

    msg = f"{len(sids)} session(s) of {user.username!r} revoked by admin {admin_username!r}"
    audit("user.session.revoke_all", client_host(request), msg, actor=admin_username, target=user.username)

    url = f"/admin/users/{user.uuid}/edit?msg={len(sids)}+session(s)+revoked"
    return RedirectResponse(url=url, status_code=status.HTTP_303_SEE_OTHER)


# ------------------------------------------------------------------------------------------
# Bulk group assignment / removal
# ------------------------------------------------------------------------------------------
@router.get("/groups/add", response_class=HTMLResponse, response_model=None)
def users_groups_add_form(
    request: Request,
    state: ServerState = Depends(get_server_state),
    uuids: list[str] = Query(default_factory=list),
) -> HTMLResponse | RedirectResponse:
    if not uuids:
        return RedirectResponse(url="/admin/users?error=No+user+selected", status_code=status.HTTP_303_SEE_OTHER)
    context = {"mode": "add", "uuids": uuids, "all_groups": sorted(state.app_ctx.users.groups)}
    return templates.TemplateResponse(request, "admin/users_groups_form.html", context)


@router.post("/groups/add", response_class=HTMLResponse, response_model=None)
def users_groups_add_submit(
    request: Request,
    uuids: Annotated[list[str], Form()],
    groups: Annotated[list[str], Form(default_factory=list)],
    state: ServerState = Depends(get_server_state),
    admin_username: str = Depends(require_admin_session),
) -> HTMLResponse | RedirectResponse:
    if not groups:
        context = {
            "mode": "add",
            "uuids": uuids,
            "all_groups": sorted(state.app_ctx.users.groups),
            "error": "No group selected",
        }
        return templates.TemplateResponse(request, "admin/users_groups_form.html", context)

    before_all = state.app_ctx.users.audit_snapshot()

    state.app_ctx.users.users_add_groups(uuids, groups)

    after_all = state.app_ctx.users.audit_snapshot()
    USERS_AUDIT.log_changes(client_host(request), admin_username, before_all, after_all, "groups added")

    return RedirectResponse(url="/admin/users?msg=Groups+assigned", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/groups/remove", response_class=HTMLResponse, response_model=None)
def users_groups_remove_form(
    request: Request,
    state: ServerState = Depends(get_server_state),
    uuids: list[str] = Query(default_factory=list),
) -> HTMLResponse | RedirectResponse:
    if not uuids:
        return RedirectResponse(url="/admin/users?error=No+user+selected", status_code=status.HTTP_303_SEE_OTHER)
    context = {"mode": "remove", "uuids": uuids, "all_groups": sorted(state.app_ctx.users.groups)}
    return templates.TemplateResponse(request, "admin/users_groups_form.html", context)


@router.post("/groups/remove", response_class=HTMLResponse, response_model=None)
def users_groups_remove_submit(
    request: Request,
    uuids: Annotated[list[str], Form()],
    groups: Annotated[list[str], Form(default_factory=list)],
    state: ServerState = Depends(get_server_state),
    admin_username: str = Depends(require_admin_session),
) -> HTMLResponse | RedirectResponse:
    if not groups:
        context = {
            "mode": "remove",
            "uuids": uuids,
            "all_groups": sorted(state.app_ctx.users.groups),
            "error": "No group selected",
        }
        return templates.TemplateResponse(request, "admin/users_groups_form.html", context)

    before_all = state.app_ctx.users.audit_snapshot()

    state.app_ctx.users.users_remove_groups(uuids, groups)

    after_all = state.app_ctx.users.audit_snapshot()
    USERS_AUDIT.log_changes(client_host(request), admin_username, before_all, after_all, "groups removed")

    return RedirectResponse(url="/admin/users?msg=Groups+removed", status_code=status.HTTP_303_SEE_OTHER)


# ------------------------------------------------------------------------------------------
# Custom attribute management (add/remove a column across every user)
# ------------------------------------------------------------------------------------------
@router.get("/attributes", response_class=HTMLResponse)
def users_attributes_page(request: Request, state: ServerState = Depends(get_server_state)) -> HTMLResponse:
    context = {"attribs": sorted(state.app_ctx.users.get_cust_attribs_list())}
    return templates.TemplateResponse(request, "admin/users_attributes.html", context)


@router.post("/attributes/add", response_class=HTMLResponse, response_model=None)
def users_attributes_add(
    request: Request,
    name: Annotated[str, Form()],
    state: ServerState = Depends(get_server_state),
    admin_username: str = Depends(require_admin_session),
) -> HTMLResponse | RedirectResponse:
    name = name.strip()
    attribs = state.app_ctx.users.get_cust_attribs_list()

    error: str | None = None
    if not name:
        error = "Attribute name is required"
    elif name.lower() in UserField.reserved_keys():
        error = f'"{name}" is reserved internally'
    elif any(name.lower() == a.lower() for a in attribs):
        error = f'"{name}" already exists'

    if error:
        return templates.TemplateResponse(request, "admin/users_attributes.html", {"attribs": attribs, "error": error})

    state.app_ctx.users.modify_custom_attribs([name])
    msg = f"User attribute {shorten(name)!r} added by admin {admin_username!r}"
    audit("user.attribute.add", client_host(request), msg, actor=admin_username, target=name)

    return RedirectResponse(url="/admin/users?msg=Attribute+added", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/attributes/remove", response_class=HTMLResponse, response_model=None)
def users_attributes_remove(
    request: Request,
    names: Annotated[list[str], Form(default_factory=list)],
    state: ServerState = Depends(get_server_state),
    admin_username: str = Depends(require_admin_session),
) -> HTMLResponse | RedirectResponse:
    if not names:
        attribs = state.app_ctx.users.get_cust_attribs_list()
        context = {"attribs": attribs, "error": "No attribute selected"}
        return templates.TemplateResponse(request, "admin/users_attributes.html", context)

    state.app_ctx.users.remove_custom_attribs(names)
    for name in names:
        msg = f"User attribute {shorten(name)!r} removed from every user by admin {admin_username!r}"
        audit(
            "user.attribute.remove",
            client_host(request),
            msg,
            actor=admin_username,
            target=name,
            level=logging.WARNING,
        )

    return RedirectResponse(url="/admin/users?msg=Attribute(s)+removed", status_code=status.HTTP_303_SEE_OTHER)


# ------------------------------------------------------------------------------------------
# CSV import / export
# ------------------------------------------------------------------------------------------
@router.get("/import", response_class=HTMLResponse)
def users_import_form(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "admin/users_import.html")


@router.post("/import", response_class=HTMLResponse, response_model=None)
async def users_import_submit(
    request: Request,
    state: ServerState = Depends(get_server_state),
    admin_username: str = Depends(require_admin_session),
    file: UploadFile = File(...),
) -> HTMLResponse | RedirectResponse:
    tmp_path: str | None = None
    try:
        content = await file.read()
        with tempfile.NamedTemporaryFile(delete=False, suffix=".csv") as tmp:
            tmp.write(content)
            tmp_path = tmp.name
        before_all = await asyncio.to_thread(state.app_ctx.users.audit_snapshot)
        await asyncio.to_thread(state.app_ctx.users.csv_import, tmp_path)
    except Exception as e:
        return templates.TemplateResponse(request, "admin/users_import.html", {"error": str(e)})
    finally:
        if tmp_path:
            os.unlink(tmp_path)

    after_all = await asyncio.to_thread(state.app_ctx.users.audit_snapshot)
    counts = USERS_AUDIT.log_changes(client_host(request), admin_username, before_all, after_all, "CSV import")

    for uuid, after in after_all.items():
        await _revoke_changed_account(state, before_all.get(uuid), after)

    msg = f"Users imported by admin {admin_username!r} ({counts['user.create']} created, "
    msg += f"{counts['user.update']} updated)"
    audit("user.import", client_host(request), msg, actor=admin_username)

    return RedirectResponse(url="/admin/users?msg=Users+imported", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/export", response_model=None)
def users_export(
    request: Request,
    state: ServerState = Depends(get_server_state),
    admin_username: str = Depends(require_admin_session),
) -> FileResponse | RedirectResponse:
    include_hashes = is_loopback(request)

    fd, tmp_path_str = tempfile.mkstemp(suffix=".csv")
    os.close(fd)
    tmp_path = Path(tmp_path_str)

    try:
        state.app_ctx.users.csv_export(tmp_path, overwrite=True, with_hashes=include_hashes)
    except Exception:
        os.unlink(tmp_path)
        return RedirectResponse(url="/admin/users?error=Export+failed", status_code=status.HTTP_303_SEE_OTHER)

    if include_hashes:
        msg, level = f"Users exported with their password hashes by admin {admin_username!r}", logging.WARNING
    else:
        msg, level = f"Users exported without their password hashes by admin {admin_username!r}", logging.INFO

    audit("user.export", client_host(request), msg, actor=admin_username, level=level)

    return FileResponse(
        tmp_path,
        media_type="text/csv",
        filename="users_export.csv",
        background=BackgroundTask(os.unlink, tmp_path),
    )
