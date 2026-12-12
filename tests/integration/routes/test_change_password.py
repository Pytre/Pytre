"""
Integration test for the POST /change-password route.

Tests that never reach a successful password change (missing/invalid token) use the plain
`client` fixture (read-only). Tests that actually change the password use `isolated_client`
instead, since that writes to the KeePass database - see conftest.py.
"""

import asyncio
import logging
import time

import pytest

from Pytre_Core.users import AuthType, User, hash_password
from tests.conftest import audit_fields, audit_records
from tests.integration.conftest import TEST_USER_PASSWORD, TEST_USERNAME
from tests.integration.routes.conftest import client_from, event_loop_is_running, start_session

pytestmark = pytest.mark.integration


def _login(client, password: str = TEST_USER_PASSWORD) -> str:
    response = client.post("/login", json={"username": TEST_USERNAME, "password": password})
    return response.json()["access_token"]


def test_change_password_requires_a_token(client):
    response = client.post("/change-password", json={"new_password": "a-new-password"})

    assert response.status_code == 401


def test_change_password_rejects_invalid_token(client):
    headers = {"Authorization": "Bearer not-a-real-token"}

    response = client.post("/change-password", json={"new_password": "a-new-password"}, headers=headers)

    assert response.status_code == 401


def test_change_password_rejects_token_for_a_nonexistent_user(client):
    """username_from_token()'s user.exists check (shared by every route behind
    require_access_token) must reject a well-formed, correctly-signed token whose subject
    doesn't correspond to any real account - e.g. a deleted user, or a forged token. This used
    to be a check specific to /change-password; it's now centralized upstream, this is the
    regression test for that move."""
    _session, _refresh_token, forged_token = start_session(client, "no-such-user")
    headers = {"Authorization": f"Bearer {forged_token}"}

    response = client.post("/change-password", json={"new_password": "x"}, headers=headers)

    assert response.status_code == 401


def test_change_password_updates_password_and_returns_new_tokens(isolated_client):
    """A fresh refresh_token and access_token are returned so the client isn't locked out by
    its own password change - whether either happens to be string-identical to the old one is
    irrelevant (JWT claims only have second-level precision), what matters is that the old
    access token stops working, which test_old_token_is_rejected_after_password_change
    verifies separately."""
    token = _login(isolated_client)
    headers = {"Authorization": f"Bearer {token}"}

    response = isolated_client.post("/change-password", json={"new_password": "a-new-password"}, headers=headers)

    assert response.status_code == 200
    assert response.json()["refresh_token"]
    assert response.json()["access_token"]


def test_old_token_is_rejected_after_password_change(isolated_client):
    token = _login(isolated_client)
    headers = {"Authorization": f"Bearer {token}"}
    # password_changed_at and the JWT "iat" claim are both second-precision - without this,
    # a login and a password change landing in the same wall-clock second are indistinguishable
    # in order, so the revocation check below could pass by pure timing luck.
    time.sleep(1)
    isolated_client.post("/change-password", json={"new_password": "a-new-password"}, headers=headers)

    # the token used to authenticate the change is now stale - password_changed_at moved forward
    response = isolated_client.post("/change-password", json={"new_password": "another-password"}, headers=headers)

    assert response.status_code == 401


def test_can_login_with_new_password_after_change(isolated_client):
    token = _login(isolated_client)
    headers = {"Authorization": f"Bearer {token}"}
    isolated_client.post("/change-password", json={"new_password": "a-new-password"}, headers=headers)

    response = isolated_client.post("/login", json={"username": TEST_USERNAME, "password": "a-new-password"})

    assert response.status_code == 200
    assert response.json()["access_token"]


def test_cannot_login_with_old_password_after_change(isolated_client):
    token = _login(isolated_client)
    headers = {"Authorization": f"Bearer {token}"}
    isolated_client.post("/change-password", json={"new_password": "a-new-password"}, headers=headers)

    response = isolated_client.post("/login", json={"username": TEST_USERNAME, "password": TEST_USER_PASSWORD})

    assert response.status_code == 401


def test_change_password_hashes_and_saves_outside_the_event_loop(isolated_client, monkeypatch):
    """Argon2 and the KeePass save are blocking: run on the event loop, they would freeze every other request."""
    token = _login(isolated_client)
    headers = {"Authorization": f"Bearer {token}"}
    loop_running: dict[str, bool] = {}

    def spy_hash(password: str) -> str:
        loop_running["hash"] = event_loop_is_running()
        return hash_password(password)

    real_save = User.save

    def spy_save(self, save_db: bool = True) -> None:
        loop_running["save"] = event_loop_is_running()
        real_save(self, save_db)

    monkeypatch.setattr("Pytre_Server.routes.client_auth.hash_password", spy_hash)
    monkeypatch.setattr(User, "save", spy_save)

    response = isolated_client.post("/change-password", json={"new_password": "a-new-password"}, headers=headers)

    assert response.status_code == 200
    assert loop_running == {"hash": False, "save": False}


def test_change_password_is_audited_with_the_client_address_but_never_the_password(isolated_client, caplog):
    remote_client = client_from(isolated_client, "10.0.0.7")
    headers = {"Authorization": f"Bearer {_login(remote_client)}"}

    with caplog.at_level(logging.INFO):
        remote_client.post("/change-password", json={"new_password": "a-new-password"}, headers=headers)

    [record] = audit_records(caplog, "client.password_change")
    assert record.levelno == logging.INFO
    assert record.message == f"User '{TEST_USERNAME}' changed their password from 10.0.0.7"
    assert audit_fields(record) == {
        "event": "client.password_change",
        "actor": TEST_USERNAME,
        "ip": "10.0.0.7",
        "target": TEST_USERNAME,
        "changes": None,
    }
    assert not any("a-new-password" in r.getMessage() for r in caplog.records)


def test_change_password_refused_is_not_audited(client, caplog):
    with caplog.at_level(logging.INFO):
        client.post("/change-password", json={"new_password": "a-new-password"})

    assert audit_records(caplog) == []


def test_change_password_ends_the_other_sessions_and_keeps_the_client_signed_in(isolated_client):
    """The other computers of the user sign in again with the new password; the one changing it gets a new session"""
    other_refresh_token = isolated_client.post(
        "/login", json={"username": TEST_USERNAME, "password": TEST_USER_PASSWORD}
    ).json()["refresh_token"]
    headers = {"Authorization": f"Bearer {_login(isolated_client)}"}
    time.sleep(1)  # password_changed_at and "iat" are second-precision, see test_old_token_is_rejected_*

    response = isolated_client.post("/change-password", json={"new_password": "a-new-password"}, headers=headers)

    assert response.status_code == 200
    assert isolated_client.post("/refresh", json={"refresh_token": other_refresh_token}).status_code == 401
    new_refresh_token = response.json()["refresh_token"]
    assert isolated_client.post("/refresh", json={"refresh_token": new_refresh_token}).status_code == 200
    sessions = isolated_client.app.state.server.resources.sessions
    assert len(asyncio.run(sessions.user_active_sessions(TEST_USERNAME))) == 1


@pytest.mark.parametrize("auth_type", [AuthType.LOCAL, AuthType.OIDC])
def test_change_password_is_refused_to_an_account_without_password(isolated_client, auth_type):
    """A Local or OIDC account never signs in with a password: setting one would be useless, and would end its
    other sessions"""
    users = isolated_client.app.state.server.app_ctx.users
    user = User(users, username="carol", detect_user=False)
    user.auth_type = auth_type
    user.save()
    client = client_from(isolated_client, "127.0.0.1")  # a Local account's tokens only work from the server itself
    _session, _refresh_token, access_token = start_session(client, "carol")
    start_session(client, "carol")  # another computer, or another instance of the client

    response = client.post(
        "/change-password",
        json={"new_password": "a-new-password"},
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == f"A {auth_type} account has no password to change"
    assert User(users, username="carol").password_hash == ""
    sessions = isolated_client.app.state.server.resources.sessions
    assert len(asyncio.run(sessions.user_active_sessions("carol"))) == 2  # none ended
