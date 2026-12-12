"""
Tests for Pytre_Client/app_remotes.py: the form of a remote, for the Local sign-in. Against a real (hidden) Tk
window, since a display is available.
"""

import time
import tkinter as tk
from tkinter import ttk
from typing import cast

import pytest

from Pytre_Client import app_remotes
from Pytre_Client.app_remotes import LOCAL_SIGN_IN_URL, RemoteDialog, RemotesWindow
from Pytre_Core.remote_address import RemoteAddress
from Pytre_Core.remote_http import RemoteLocalSignInError
from Pytre_Core.remotes import Remote
from Pytre_Core.users import AuthType, Users

pytestmark = pytest.mark.unit


class ParentWindow(tk.Toplevel):
    """Stands for the remotes window the form opens from: what the form uses of it"""

    def __init__(self, master: tk.Misc):
        super().__init__(master)
        self.remotes = None
        self.remotes_modified = False

    def tree_refresh(self, notify_end: bool = True) -> None:
        pass


@pytest.fixture
def parent(root):
    window = ParentWindow(root)
    yield window
    window.destroy()


def open_form(parent: ParentWindow, remote: Remote | None = None) -> RemoteDialog:
    return RemoteDialog(cast(RemotesWindow, parent), remote)


def states(dialog: RemoteDialog) -> dict[str, str]:
    """Whether each field can be filled in: "normal" or "disabled" """
    keys = ("url", "port", "username", "password", "allow_unsecure_channel")
    return {key: str(dialog.entries[key].w_entry.cget("state")) for key in keys}


def choose(dialog: RemoteDialog, auth_type: AuthType) -> None:
    dialog.entries["auth_method"].var.set(str(auth_type))


def test_local_is_offered(parent):
    dialog = open_form(parent)

    combobox = dialog.entries["auth_method"].w_entry
    assert isinstance(combobox, ttk.Combobox)
    assert str(AuthType.LOCAL) in combobox.cget("values")


def test_local_fills_in_the_url_and_the_account_and_leaves_only_the_port(parent):
    dialog = open_form(parent)
    dialog.entries["url"].var.set("https://pytre.example.com")

    choose(dialog, AuthType.LOCAL)

    assert dialog.entries["url"].var.get() == LOCAL_SIGN_IN_URL
    assert dialog.entries["username"].var.get() == Users.get_current_username()
    assert states(dialog) == {
        "url": "disabled",
        "port": "normal",
        "username": "disabled",
        "password": "disabled",
        "allow_unsecure_channel": "disabled",
    }


def test_local_unchecks_plain_http_as_it_needs_no_permission(parent):
    """A local remote reaches this machine only, where plain HTTP is always allowed"""
    dialog = open_form(parent)
    dialog.entries["allow_unsecure_channel"].var.set(True)

    choose(dialog, AuthType.LOCAL)

    assert dialog.entries["allow_unsecure_channel"].var.get() is False


def test_leaving_local_makes_the_fields_editable_again(parent):
    dialog = open_form(parent)
    choose(dialog, AuthType.LOCAL)

    choose(dialog, AuthType.BASIC)

    assert set(states(dialog).values()) == {"normal"}


def test_oidc_keeps_the_url_editable(parent):
    dialog = open_form(parent)
    dialog.entries["url"].var.set("https://pytre.example.com")

    choose(dialog, AuthType.OIDC)

    assert dialog.entries["url"].var.get() == "https://pytre.example.com"
    assert states(dialog) == {
        "url": "normal",
        "port": "normal",
        "username": "disabled",
        "password": "disabled",
        "allow_unsecure_channel": "normal",
    }


def test_deployed_local_remote_has_every_field_disabled(parent):
    remote = Remote(None, RemoteAddress("http://127.0.0.1", 8000, "alice", auth_method=AuthType.LOCAL, managed=True))

    dialog = open_form(parent, remote)

    assert set(states(dialog).values()) == {"disabled"}
    assert str(dialog.entries["auth_method"].w_entry.cget("state")) == "disabled"


def test_refusal_of_the_server_is_shown_when_saving(parent, monkeypatch):
    """The remote is saved, but the server refuses the account of this session: no password to ask for, the user is
    told why and the form stays open to change the method"""
    errors: list[str] = []
    monkeypatch.setattr(app_remotes.messagebox, "showerror", lambda title, message, parent: errors.append(message))
    monkeypatch.setattr(Remote, "save", lambda self, reload=True: True)

    def refused_login(self, new_session: bool = False) -> bool:
        raise RemoteLocalSignInError("No account 'alice' can sign in locally on this server")

    monkeypatch.setattr(Remote, "login", refused_login)
    dialog = open_form(parent)
    choose(dialog, AuthType.LOCAL)
    dialog.entries["port"].var.set(8000)

    dialog.remote_save()
    deadline = time.monotonic() + 5
    while not errors and time.monotonic() < deadline:
        parent.update()
        time.sleep(0.01)

    [message] = errors
    assert message.startswith("Remote enregistrée")
    assert "No account 'alice' can sign in locally on this server" in message
    assert dialog.winfo_exists()
