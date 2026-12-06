"""
Admin webui routes for the server's general settings (Pytre_Core/settings.py, KeePass-backed,
shared across the whole process) - only the fields the server itself actually reads.
Gated by require_admin_session (see admin_router.py). Saving them is only possible from the server itself
(require_local_connection): from a remote session, an admin could otherwise run their own SQL with the server's
accounts (queries folder), stop the query execution logs to hide it, or leak the NTLM hash of the service account
through a UNC path. The page itself stays visible, read-only.
The public base URL decides where the identity providers send the browsers back after an SSO sign-in.
"""

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Self

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel

from Pytre_Core.settings import Settings

from Pytre_Server.audit import audit, changes_between
from Pytre_Server.oidc import CALLBACK_PATH
from Pytre_Server.routes.admin_auth import is_loopback, require_local_connection
from Pytre_Server.server_state import ServerState, client_host, get_server_state
from Pytre_Server.templating import templates


router = APIRouter(prefix="/settings")


class SettingsForm(BaseModel):
    """The fields of settings.html, as posted and as shown. An unticked checkbox isn't posted: False then."""

    queries_folder: str = ""
    logs_are_on: bool = False
    logs_folder: str = ""
    public_base_url: str = ""
    plain_http_allowed: bool = False

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        return cls(
            queries_folder=str(settings.queries_folder),
            logs_are_on=settings.logs_are_on,
            logs_folder=str(settings.logs_folder),
            public_base_url=settings.public_base_url,
            plain_http_allowed=settings.plain_http_allowed,
        )

    def apply_to(self, settings: Settings) -> None:
        settings.queries_folder = Path(self.queries_folder)
        settings.logs_are_on = self.logs_are_on
        settings.logs_folder = Path(self.logs_folder)
        settings.public_base_url = self.public_base_url
        settings.plain_http_allowed = self.plain_http_allowed


@dataclass
class _SettingsContext:
    """What settings.html shows: the fields of the form, and whether they can be changed from this connection."""

    form: SettingsForm
    is_local: bool
    msg: str | None = None
    error: str | None = None

    def to_dict(self) -> dict:
        return {
            "values": self.form.model_dump(),
            "is_local": self.is_local,
            "msg": self.msg,
            "error": self.error,
            "sso_callback_path": CALLBACK_PATH,
        }


@router.get("", response_class=HTMLResponse)
def settings_page(
    request: Request,
    state: ServerState = Depends(get_server_state),
    msg: str | None = None,
    error: str | None = None,
) -> HTMLResponse:

    form = SettingsForm.from_settings(state.app_ctx.settings)
    context = _SettingsContext(form, is_local=is_loopback(request), msg=msg, error=error)

    return templates.TemplateResponse(request, "admin/settings.html", context.to_dict())


@router.post("", response_class=HTMLResponse, response_model=None)
def settings_save(
    request: Request,
    settings_form: Annotated[SettingsForm, Form()],
    state: ServerState = Depends(get_server_state),
    admin_username: str = Depends(require_local_connection),
) -> HTMLResponse | RedirectResponse:

    settings = state.app_ctx.settings
    original = SettingsForm.from_settings(settings)
    before = settings.audit_fields()

    settings_form.apply_to(settings)

    try:
        settings.save()
    except (LookupError, ValueError, OSError) as e:
        original.apply_to(settings)  # restore valid values
        context = _SettingsContext(settings_form, is_local=is_loopback(request), error=str(e))
        return templates.TemplateResponse(request, "admin/settings.html", context.to_dict())

    changes = changes_between(before, settings.audit_fields())
    if changes:
        host = client_host(request)
        msg = f"Settings changed by admin {admin_username!r}"
        audit("settings.update", host, msg, actor=admin_username, changes=changes, level=logging.WARNING)

    return RedirectResponse(url="/admin/settings?msg=Settings+saved", status_code=status.HTTP_303_SEE_OTHER)
