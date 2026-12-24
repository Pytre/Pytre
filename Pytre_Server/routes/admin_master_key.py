"""
Admin webui routes for the server's database master password.
Gated by require_admin_session (see admin_router.py)

- Set/Delete change only the value stored in the OS keyring - what the server will try to use
  on its NEXT restart. If the new value doesn't match what actually protects the database file,
  the server will fail to start until this is corrected.

- Change re-encrypts Pytre.db with a new password immediately and updates the keyring to match -
  so the running process keeps working and the next restart still succeeds.

Bootstrap/disaster-recovery tooling, not a routine "change password" action.

Every action, and the form to set a value, only answers local connections (require_local_connection): a stolen
admin session can't reveal or change the password remotely. The page itself stays visible, without its actions.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from keyring.errors import KeyringError

from Pytre_Server.audit import audit
from Pytre_Server.master_key import delete_master_key, get_master_key, set_master_key
from Pytre_Server.routes.admin_auth import is_loopback, require_local_connection
from Pytre_Server.server_state import ServerState, client_host, get_server_state
from Pytre_Server.templating import templates

router = APIRouter(prefix="/master-key")


def _context(msg: str | None = None, error: str | None = None, is_local: bool = True) -> dict:
    return {
        "key_exists": get_master_key() is not None,
        "is_local": is_local,
        "msg": msg,
        "error": error,
    }


@router.get("", response_class=HTMLResponse)
def master_key_page(request: Request, msg: str | None = None, error: str | None = None) -> HTMLResponse:
    context = _context(msg=msg, error=error, is_local=is_loopback(request))
    return templates.TemplateResponse(request, "admin/master_key.html", context)


@router.get("/set-form", response_class=HTMLResponse, dependencies=[Depends(require_local_connection)])
def master_key_set_form(request: Request, error: str | None = None) -> HTMLResponse:
    return templates.TemplateResponse(request, "admin/master_key_set_form.html", {"error": error})


@router.post("/reveal")
def master_key_reveal(
    request: Request, admin_username: str = Depends(require_local_connection)
) -> dict[str, str | None]:
    msg = f"Master key revealed by admin {admin_username!r}"
    audit("master_key.reveal", client_host(request), msg, actor=admin_username, level=logging.WARNING)
    return {"value": get_master_key()}


@router.post("/delete")
def master_key_delete(request: Request, admin_username: str = Depends(require_local_connection)) -> RedirectResponse:
    delete_master_key()
    msg = f"Master key deleted from keyring by admin {admin_username!r}"
    audit("master_key.delete", client_host(request), msg, actor=admin_username, level=logging.WARNING)
    return RedirectResponse(url="/admin/master-key?msg=Master+key+deleted", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/set", response_class=HTMLResponse, response_model=None)
def master_key_set(
    request: Request,
    password: Annotated[str, Form()] = "",
    confirm_password: Annotated[str, Form()] = "",
    admin_username: str = Depends(require_local_connection),
) -> HTMLResponse | RedirectResponse:

    error: str | None = None
    if not password:
        error = "Password is required"
    elif password != confirm_password:
        error = "Passwords do not match"

    if error:
        return templates.TemplateResponse(request, "admin/master_key_set_form.html", _context(error=error))

    set_master_key(password)

    msg = f"Master key set/changed in keyring by admin {admin_username!r}"
    audit("master_key.set", client_host(request), msg, actor=admin_username, level=logging.WARNING)

    return RedirectResponse(url="/admin/master-key?msg=Master+key+saved", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/change-db-password", response_class=HTMLResponse, response_model=None)
def master_key_change_db_password(
    request: Request,
    password: Annotated[str, Form()] = "",
    confirm_password: Annotated[str, Form()] = "",
    state: ServerState = Depends(get_server_state),
    admin_username: str = Depends(require_local_connection),
) -> HTMLResponse | RedirectResponse:

    error: str | None = None
    if not password:
        error = "Password is required"
    elif password != confirm_password:
        error = "Passwords do not match"

    if error:
        return templates.TemplateResponse(request, "admin/master_key_set_form.html", _context(error=error))

    kee = state.app_ctx.kee
    current_password = kee.password  # kept by pwd_change() if it fails

    try:
        set_master_key(password)  # keyring first: if it can't be written, nothing has changed yet and return error
    except KeyringError as e:
        error = f"Storing the new password in the keyring failed, nothing was changed: {e}"
        return templates.TemplateResponse(request, "admin/master_key_set_form.html", _context(error=error))

    try:
        kee.pwd_change(password, force_save=True)
    except Exception as e:
        error = f"Database password change failed: {e}"
        try:
            set_master_key(current_password)  # restore keyring stored password to stay synced
        except KeyringError as restore_err:
            error += (
                f". Putting the current password back in the keyring failed too ({restore_err}): the keyring holds"
                " the new password while the database keeps the current one, change the password again once the"
                " database can be saved, before the server restarts"
            )
        return templates.TemplateResponse(request, "admin/master_key_set_form.html", _context(error=error))

    msg = f"Database master password changed (Pytre.db re-encrypted) by admin {admin_username!r}"
    audit("master_key.db_password_change", client_host(request), msg, actor=admin_username, level=logging.WARNING)

    return RedirectResponse(
        url="/admin/master-key?msg=Database+password+changed", status_code=status.HTTP_303_SEE_OTHER
    )
