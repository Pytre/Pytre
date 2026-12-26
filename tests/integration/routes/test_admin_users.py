"""
Integration tests for the /admin/users routes (Pytre_Server/routes/admin_users.py) - list,
create, edit, delete. Uses `isolated_admin_client` for anything that writes to the KeePass database.
"""

import logging
import re
from datetime import UTC

import pytest

from Pytre_Core.users import verify_password
from Pytre_Server.sessions import RevokeReason
from tests.conftest import audit_fields, audit_records
from tests.integration.conftest import TEST_USERNAME
from tests.integration.routes.conftest import TESTCLIENT_HOST, revoked_reason, start_session

pytestmark = pytest.mark.integration


def _find_uuid(html: str, username: str) -> str:
    """Extracts a user's edit-link uuid from the rendered list page, by scanning the row that
    contains their username."""
    for row in html.split("<tr>"):
        if f">{username}<" in row:
            match = re.search(r"/admin/users/([0-9a-f-]+)/edit", row)
            assert match is not None
            return match.group(1)
    raise AssertionError(f"{username} not found in list page")


def test_users_list_renders_empty(admin_client):
    response = admin_client.get("/admin/users")
    assert response.status_code == 200
    assert "<table" in response.text


def test_users_list_shows_existing_user(admin_client):
    response = admin_client.get("/admin/users")
    assert response.status_code == 200
    assert "test_user" in response.text


def test_users_list_recovers_from_a_reload_failure_on_a_plain_page_view(admin_client, monkeypatch):
    """users_list() always attempts get_all_users(reload=True) on every normal page view, not
    just via the /reload button - it must fall back to reload=False + an error message rather
    than crash with an unhandled 500 if that reload fails."""
    from Pytre_Core.users import Users

    original = Users.get_all_users

    def _raise_on_reload(self, reload=True):
        if reload:
            raise RuntimeError("boom")
        return original(self, reload=reload)

    monkeypatch.setattr(Users, "get_all_users", _raise_on_reload)

    response = admin_client.get("/admin/users")

    assert response.status_code == 200
    assert "Load failed: boom" in response.text
    assert "test_user" in response.text  # falls back to the already-loaded data, not an empty list


def test_create_user_succeeds_and_appears_in_list(isolated_admin_client):
    response = isolated_admin_client.post(
        "/admin/users/new",
        data={
            "username": "new_admin",
            "display_name": "New Admin",
            "admin": "1",
            "auth_type": "basic",
            "password": "s3cret!",
            "groups": ["sales", "it", "ops"],
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/users?msg=User+saved"

    list_page = isolated_admin_client.get("/admin/users")
    assert "new_admin" in list_page.text
    assert "New Admin" in list_page.text
    assert "it" in list_page.text and "ops" in list_page.text


def test_create_user_is_logged_with_the_admin_username(isolated_admin_client, caplog):
    with caplog.at_level(logging.INFO):
        isolated_admin_client.post(
            "/admin/users/new",
            data={"username": "logged_user", "display_name": "", "auth_type": "none", "password": ""},
        )

    [record] = audit_records(caplog, "user.create")
    assert record.levelno == logging.INFO
    assert record.message.startswith(f"User 'logged_user' created by admin '{TEST_USERNAME}' from {TESTCLIENT_HOST}")
    assert audit_fields(record)["actor"] == TEST_USERNAME
    assert audit_fields(record)["target"] == "logged_user"


def test_create_user_blank_username_reports_error(isolated_admin_client):
    """UserForm accepts an empty string (a required Form(...) parameter would have been treated as
    missing and answered with a 422), so the request reaches User.save() and its own blank-username
    check - the form is re-rendered with that message."""
    response = isolated_admin_client.post(
        "/admin/users/new",
        data={"username": "", "display_name": "", "auth_type": "none", "password": ""},
    )
    assert response.status_code == 200
    match = re.search(r'<p class="error form-error">(.*?)</p>', response.text)
    assert match is not None
    assert match.group(1) == "The user must have an id"


def test_create_user_duplicate_username_reports_error(isolated_admin_client):
    isolated_admin_client.post(
        "/admin/users/new",
        data={"username": "dup_user", "display_name": "", "auth_type": "none", "password": ""},
        follow_redirects=False,
    )

    response = isolated_admin_client.post(
        "/admin/users/new",
        data={"username": "dup_user", "display_name": "Second", "auth_type": "none", "password": ""},
    )
    assert response.status_code == 200
    assert "<form" in response.text  # re-rendered form, not a redirect
    match = re.search(r'<p class="error form-error">(.*?)</p>', response.text)
    assert match is not None
    assert "dup_user" in match.group(1)


def test_edit_user_updates_fields_including_admin_promotion(isolated_admin_client):
    isolated_admin_client.post(
        "/admin/users/new",
        data={"username": "promote_me", "display_name": "Before", "auth_type": "none", "password": ""},
        follow_redirects=False,
    )
    list_page = isolated_admin_client.get("/admin/users")
    uuid = _find_uuid(list_page.text, "promote_me")

    response = isolated_admin_client.post(
        f"/admin/users/{uuid}/edit",
        data={
            "username": "promote_me",
            "display_name": "After",
            "admin": "1",  # the exact use case a future admin login page will need
            "auth_type": "none",
            "password": "",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303

    edit_page = isolated_admin_client.get(f"/admin/users/{uuid}/edit")
    assert 'value="After"' in edit_page.text
    assert 'name="admin" value="1" checked' in edit_page.text


def test_create_user_without_admin_checkbox_is_not_admin(isolated_admin_client):
    """Regression: an unchecked checkbox sends no field at all, so UserForm.admin must fall back to
    False - testing it against None (as the former `str | None` parameter allowed) made every
    saved user an admin."""
    isolated_admin_client.post(
        "/admin/users/new",
        data={"username": "plain_user", "display_name": "", "auth_type": "none", "password": ""},
        follow_redirects=False,
    )
    uuid = _find_uuid(isolated_admin_client.get("/admin/users").text, "plain_user")

    edit_page = isolated_admin_client.get(f"/admin/users/{uuid}/edit")

    assert 'name="admin" value="1"' in edit_page.text  # the checkbox itself is rendered
    assert 'name="admin" value="1" checked' not in edit_page.text


def test_edit_user_unchecking_admin_demotes_them(isolated_admin_client):
    isolated_admin_client.post(
        "/admin/users/new",
        data={
            "username": "demote_me",
            "display_name": "",
            "admin": "1",
            "auth_type": "none",
            "password": "",
        },
        follow_redirects=False,
    )
    uuid = _find_uuid(isolated_admin_client.get("/admin/users").text, "demote_me")
    assert 'name="admin" value="1" checked' in isolated_admin_client.get(f"/admin/users/{uuid}/edit").text

    isolated_admin_client.post(
        f"/admin/users/{uuid}/edit",
        data={"username": "demote_me", "display_name": "", "auth_type": "none", "password": ""},
        follow_redirects=False,
    )

    edit_page = isolated_admin_client.get(f"/admin/users/{uuid}/edit")
    assert 'name="admin" value="1" checked' not in edit_page.text


def test_edit_user_blank_password_preserves_existing_hash(isolated_admin_client):
    from Pytre_Core.context import AppContext

    isolated_admin_client.post(
        "/admin/users/new",
        data={
            "username": "keep_pwd",
            "display_name": "",
            "auth_type": "basic",
            "password": "OriginalPass1",
        },
        follow_redirects=False,
    )
    list_page = isolated_admin_client.get("/admin/users")
    uuid = _find_uuid(list_page.text, "keep_pwd")

    isolated_admin_client.post(
        f"/admin/users/{uuid}/edit",
        data={
            "username": "keep_pwd",
            "display_name": "Updated title only",
            "auth_type": "basic",
            "password": "",  # left blank on purpose
        },
        follow_redirects=False,
    )

    app_ctx = AppContext(master_key="password")
    user = app_ctx.users.find_user_by_uuid(uuid)
    assert user is not None
    assert user.display_name == "Updated title only"
    assert verify_password("OriginalPass1", user.password_hash) is True


def test_edit_user_new_password_is_hashed_and_verifiable(isolated_admin_client):
    from Pytre_Core.context import AppContext

    isolated_admin_client.post(
        "/admin/users/new",
        data={"username": "change_pwd", "display_name": "", "auth_type": "basic", "password": "OldPass1"},
        follow_redirects=False,
    )
    list_page = isolated_admin_client.get("/admin/users")
    uuid = _find_uuid(list_page.text, "change_pwd")

    isolated_admin_client.post(
        f"/admin/users/{uuid}/edit",
        data={
            "username": "change_pwd",
            "display_name": "",
            "auth_type": "basic",
            "password": "NewPass2",
        },
        follow_redirects=False,
    )

    app_ctx = AppContext(master_key="password")
    user = app_ctx.users.find_user_by_uuid(uuid)
    assert user is not None
    assert verify_password("NewPass2", user.password_hash) is True
    assert verify_password("OldPass1", user.password_hash) is False


def test_edit_unknown_uuid_redirects_to_list_with_error(isolated_admin_client):
    response = isolated_admin_client.get(
        "/admin/users/00000000-0000-0000-0000-000000000000/edit", follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/users?error=User+not+found"


def test_delete_single_user(isolated_admin_client):
    isolated_admin_client.post(
        "/admin/users/new",
        data={"username": "delete_me", "display_name": "", "auth_type": "none", "password": ""},
        follow_redirects=False,
    )
    list_page = isolated_admin_client.get("/admin/users")
    uuid = _find_uuid(list_page.text, "delete_me")

    response = isolated_admin_client.post(f"/admin/users/{uuid}/delete", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/users?msg=User+deleted"

    list_page_after = isolated_admin_client.get("/admin/users")
    assert "delete_me" not in list_page_after.text


def test_delete_single_user_is_logged_with_the_admin_username(isolated_admin_client, caplog):
    isolated_admin_client.post(
        "/admin/users/new",
        data={"username": "delete_me_logged", "display_name": "", "auth_type": "none", "password": ""},
    )
    list_page = isolated_admin_client.get("/admin/users")
    uuid = _find_uuid(list_page.text, "delete_me_logged")

    with caplog.at_level(logging.INFO):
        isolated_admin_client.post(f"/admin/users/{uuid}/delete")

    assert any(f"User 'delete_me_logged' deleted by admin '{TEST_USERNAME}'" in r.message for r in caplog.records)


def test_delete_unknown_uuid_redirects_with_error(isolated_admin_client):
    response = isolated_admin_client.post(
        "/admin/users/00000000-0000-0000-0000-000000000000/delete", follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/users?error=User+not+found"


def test_bulk_delete_removes_all_selected(isolated_admin_client):
    for username in ("bulk_a", "bulk_b"):
        isolated_admin_client.post(
            "/admin/users/new",
            data={"username": username, "display_name": "", "auth_type": "none", "password": ""},
            follow_redirects=False,
        )
    list_page = isolated_admin_client.get("/admin/users")
    uuid_a = _find_uuid(list_page.text, "bulk_a")
    uuid_b = _find_uuid(list_page.text, "bulk_b")

    response = isolated_admin_client.post(
        "/admin/users/delete", data={"uuids": [uuid_a, uuid_b]}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/users?msg=2+user(s)+deleted"

    list_page_after = isolated_admin_client.get("/admin/users")
    assert "bulk_a" not in list_page_after.text
    assert "bulk_b" not in list_page_after.text


def test_bulk_delete_is_logged_per_user_with_the_admin_username(isolated_admin_client, caplog):
    for username in ("bulk_log_a", "bulk_log_b"):
        isolated_admin_client.post(
            "/admin/users/new", data={"username": username, "display_name": "", "auth_type": "none", "password": ""}
        )
    list_page = isolated_admin_client.get("/admin/users")
    uuid_a = _find_uuid(list_page.text, "bulk_log_a")
    uuid_b = _find_uuid(list_page.text, "bulk_log_b")

    with caplog.at_level(logging.INFO):
        isolated_admin_client.post("/admin/users/delete", data={"uuids": [uuid_a, uuid_b]})

    records = audit_records(caplog, "user.delete")
    assert [r.message for r in records] == [
        f"User 'bulk_log_a' deleted by admin '{TEST_USERNAME}' from {TESTCLIENT_HOST}",
        f"User 'bulk_log_b' deleted by admin '{TEST_USERNAME}' from {TESTCLIENT_HOST}",
    ]
    assert all(r.levelno == logging.WARNING for r in records)


def test_bulk_delete_reports_partial_failure(isolated_admin_client):
    isolated_admin_client.post(
        "/admin/users/new",
        data={"username": "bulk_real", "display_name": "", "auth_type": "none", "password": ""},
        follow_redirects=False,
    )
    list_page = isolated_admin_client.get("/admin/users")
    uuid_real = _find_uuid(list_page.text, "bulk_real")
    fake_uuid = "00000000-0000-0000-0000-000000000000"

    response = isolated_admin_client.post(
        "/admin/users/delete", data={"uuids": [uuid_real, fake_uuid]}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/users?msg=1+user(s)+deleted,+1+error(s)"


# ------------------------------------------------------------------------------------------
# Reload
# ------------------------------------------------------------------------------------------
def test_reload_users_redirects_to_the_list(isolated_admin_client):
    """Post/Redirect/Get: the browser must land back on a GET-able URL, never stay parked on
    this POST-only one (a page refresh there would resubmit the POST)."""
    response = isolated_admin_client.post("/admin/users/reload", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/admin/users?msg=Users+reloaded"

    response = isolated_admin_client.get(response.headers["location"])
    assert "Users reloaded" in response.text


def test_reload_users_reports_a_failed_reload(isolated_admin_client, monkeypatch):
    """Regression: users_list()'s own fallback (its except branch) must call get_all_users()
    with reload=False, so a persistent reload failure doesn't also break rendering the error
    page itself - only the initial reload=True attempt is meant to fail."""
    from Pytre_Core.users import Users

    original = Users.get_all_users

    def _raise_on_reload(self, reload=True):
        if reload:
            raise RuntimeError("boom")
        return original(self, reload=reload)

    monkeypatch.setattr(Users, "get_all_users", _raise_on_reload)

    response = isolated_admin_client.post("/admin/users/reload")

    assert response.status_code == 200
    assert "Load failed: boom" in response.text
    assert "Users reloaded" not in response.text


def test_reload_users_route_explicitly_requests_a_reload_from_disk(isolated_admin_client, monkeypatch):
    """users_list()'s own get_all_users() already defaults to reload=True (see admin_users.py),
    so a subsequent page view would pick up an outside change on its own regardless of this
    route - the route's own contract worth asserting is that it explicitly triggers reload=True
    itself, rather than relying on that default."""
    from Pytre_Core.users import Users

    calls: list[bool] = []
    original = Users.get_all_users

    def _spy(self, reload=True):
        calls.append(reload)
        return original(self, reload=reload)

    monkeypatch.setattr(Users, "get_all_users", _spy)

    isolated_admin_client.post("/admin/users/reload")

    assert True in calls


# --- OIDC link (_apply_oidc_link(), SSO link provider picker in user_form.html) ---


def _new_provider_data(issuer: str, **overrides) -> dict:
    data = {
        "label": "",
        "issuer": issuer,
        "client_id": "pytre-client",
        "client_secret": "s3cret",
        "scopes": "openid",
        "username_claim": "preferred_username",
        "enabled": "1",
    }
    data.update(overrides)
    return data


def _create_provider(client, issuer: str, **overrides) -> str:
    """Creates an OIDC provider via /admin/sso/new and returns its uuid."""
    client.post("/admin/sso/new", data=_new_provider_data(issuer, **overrides), follow_redirects=False)
    list_page = client.get("/admin/sso")
    for row in list_page.text.split("<tr>"):
        if f">{issuer}<" in row:
            match = re.search(r"/admin/sso/([0-9a-f-]+)/edit", row)
            assert match is not None
            return match.group(1)
    raise AssertionError(f"{issuer} not found in sso list page")


def _create_user(client, username: str, **fields: str) -> str:
    """Creates a blank user via /admin/users/new and returns its uuid - `fields` are extra form fields,
    e.g. no_all_group="1" to tick a checkbox."""
    client.post(
        "/admin/users/new",
        data={"username": username, "display_name": "", "auth_type": "none", "password": ""} | fields,
        follow_redirects=False,
    )
    list_page = client.get("/admin/users")
    return _find_uuid(list_page.text, username)


def _edit_user_data(username: str, **overrides) -> dict:
    data = {"username": username, "display_name": "", "auth_type": "none", "password": ""}
    data.update(overrides)
    return data


def _set_oidc_link(client, user_uuid: str, link, sso_login: str | None = None) -> None:
    """Writes the user's OIDC link (and SSO login) out of band, then makes the app reload its users"""
    from Pytre_Core.context import AppContext

    user = AppContext(master_key="password").users.find_user_by_uuid(user_uuid)
    assert user is not None
    user.oidc_link = link
    if sso_login is not None:
        user.sso_login = sso_login
    user.save()
    # the app's own Users/Kee.db was opened earlier and doesn't see this out-of-band write on its
    # own (see the Kee.db reload gotcha in the plan) - force it to resync from disk before editing.
    client.post("/admin/users/reload")


def _reloaded_user(user_uuid: str):
    from Pytre_Core.context import AppContext

    user = AppContext(master_key="password").users.find_user_by_uuid(user_uuid)
    assert user is not None
    return user


def _verified_link(issuer: str, sub: str = "sub-abc"):
    from datetime import datetime

    from Pytre_Core.users import OidcLink

    return OidcLink(issuer=issuer, sub=sub, refresh_token="rt-abc", last_verified=datetime(2026, 1, 1, tzinfo=UTC))


def test_edit_user_picking_a_provider_reserves_the_account_to_it(isolated_admin_client):
    """The sub is never typed: it is set at the first login through that provider"""
    from Pytre_Core.users import OidcLink

    issuer = "https://idp-new-link.example.com"
    _create_provider(isolated_admin_client, issuer)
    user_uuid = _create_user(isolated_admin_client, "sso_link_user")

    isolated_admin_client.post(
        f"/admin/users/{user_uuid}/edit",
        data=_edit_user_data("sso_link_user", oidc_issuer=issuer),
        follow_redirects=False,
    )

    assert _reloaded_user(user_uuid).oidc_link == OidcLink(issuer=issuer, sub="")


def test_edit_user_oidc_link_unchanged_preserves_sub_refresh_token_and_last_verified(isolated_admin_client):
    """The admin form never submits sub/refresh_token/last_verified - re-submitting the same provider must not
    silently wipe them."""
    issuer = "https://idp-preserve.example.com"
    _create_provider(isolated_admin_client, issuer)
    user_uuid = _create_user(isolated_admin_client, "sso_preserve_user")
    _set_oidc_link(isolated_admin_client, user_uuid, _verified_link(issuer))

    isolated_admin_client.post(
        f"/admin/users/{user_uuid}/edit",
        data=_edit_user_data("sso_preserve_user", oidc_issuer=issuer),
        follow_redirects=False,
    )

    assert _reloaded_user(user_uuid).oidc_link == _verified_link(issuer)


def test_edit_user_a_submitted_sub_is_ignored(isolated_admin_client):
    """No form field sends it any more: a sub sent anyway (former form, hand-made request) changes nothing"""
    issuer = "https://idp-sub-ignored.example.com"
    _create_provider(isolated_admin_client, issuer)
    user_uuid = _create_user(isolated_admin_client, "sso_sub_ignored_user")
    _set_oidc_link(isolated_admin_client, user_uuid, _verified_link(issuer))

    isolated_admin_client.post(
        f"/admin/users/{user_uuid}/edit",
        data=_edit_user_data("sso_sub_ignored_user", oidc_issuer=issuer, oidc_sub="forged-sub"),
        follow_redirects=False,
    )

    assert _reloaded_user(user_uuid).oidc_link == _verified_link(issuer)


def test_edit_user_another_provider_resets_the_link(isolated_admin_client):
    """An account of one identity provider has nothing to do with the other's: neither its sub nor its secrets
    are kept"""
    from Pytre_Core.users import OidcLink

    old_issuer = "https://idp-old.example.com"
    new_issuer = "https://idp-new.example.com"
    _create_provider(isolated_admin_client, old_issuer)
    _create_provider(isolated_admin_client, new_issuer)
    user_uuid = _create_user(isolated_admin_client, "sso_switch_user")
    _set_oidc_link(isolated_admin_client, user_uuid, _verified_link(old_issuer))

    isolated_admin_client.post(
        f"/admin/users/{user_uuid}/edit",
        data=_edit_user_data("sso_switch_user", oidc_issuer=new_issuer),
        follow_redirects=False,
    )

    assert _reloaded_user(user_uuid).oidc_link == OidcLink(issuer=new_issuer, sub="")


def test_edit_user_unlink_keeps_the_provider_and_forgets_the_identity_provider_account(isolated_admin_client):
    """The refresh token goes too: the account's current sessions can't be renewed through the old account"""
    from Pytre_Core.users import OidcLink

    issuer = "https://idp-unlink.example.com"
    _create_provider(isolated_admin_client, issuer)
    user_uuid = _create_user(isolated_admin_client, "sso_unlink_user")
    _set_oidc_link(isolated_admin_client, user_uuid, _verified_link(issuer))

    isolated_admin_client.post(
        f"/admin/users/{user_uuid}/edit",
        data=_edit_user_data("sso_unlink_user", oidc_issuer=issuer, oidc_unlink="1"),
        follow_redirects=False,
    )

    reloaded = _reloaded_user(user_uuid)
    assert reloaded.oidc_link == OidcLink(issuer=issuer, sub="")
    assert not reloaded.sso_linked


def test_edit_user_new_oidc_user_with_a_provider_keeps_the_provider(isolated_admin_client):
    issuer = "https://idp-reserved.example.com"
    _create_provider(isolated_admin_client, issuer)

    user_uuid = _create_user(isolated_admin_client, "sso_reserved_user", auth_type="oidc", oidc_issuer=issuer)

    user = isolated_admin_client.app.state.server.app_ctx.users.find_user_by_uuid(user_uuid)
    assert user is not None
    assert user.oidc_link is not None
    assert (user.oidc_link.issuer, user.oidc_link.sub) == (issuer, "")


def test_edit_user_any_provider_removes_the_link(isolated_admin_client):
    """ "Any" is the blank provider option: the link is removed and the first login may go through any provider"""
    issuer = "https://idp-blank-provider.example.com"
    _create_provider(isolated_admin_client, issuer)
    user_uuid = _create_user(isolated_admin_client, "sso_blank_provider_user")
    _set_oidc_link(isolated_admin_client, user_uuid, _verified_link(issuer))

    isolated_admin_client.post(
        f"/admin/users/{user_uuid}/edit",
        data=_edit_user_data("sso_blank_provider_user", oidc_issuer=""),
        follow_redirects=False,
    )

    assert _reloaded_user(user_uuid).oidc_link is None


def test_edit_user_without_oidc_section_keeps_the_link_and_the_sso_login(isolated_admin_client):
    """The section is only in the form when a provider is registered: its absent fields mean "unchanged", never
    "remove" - otherwise every save would drop the link"""
    issuer = "https://idp-omit.example.com"
    _create_provider(isolated_admin_client, issuer)
    user_uuid = _create_user(isolated_admin_client, "sso_omit_user", auth_type="oidc")
    _set_oidc_link(isolated_admin_client, user_uuid, _verified_link(issuer), sso_login="jean.dupont@example.com")

    isolated_admin_client.post(
        f"/admin/users/{user_uuid}/edit",
        data=_edit_user_data("sso_omit_user", auth_type="oidc"),  # no oidc_issuer/sso_login keys at all
        follow_redirects=False,
    )

    reloaded = _reloaded_user(user_uuid)
    assert reloaded.oidc_link == _verified_link(issuer)
    assert reloaded.sso_login == "jean.dupont@example.com"


def test_edit_user_saves_the_declared_sso_login(isolated_admin_client):
    issuer = "https://idp-sso-login.example.com"
    _create_provider(isolated_admin_client, issuer)
    user_uuid = _create_user(isolated_admin_client, "jdupont", auth_type="oidc")

    isolated_admin_client.post(
        f"/admin/users/{user_uuid}/edit",
        data=_edit_user_data("jdupont", auth_type="oidc", oidc_issuer="", sso_login=" jean.dupont@example.com "),
        follow_redirects=False,
    )

    assert _reloaded_user(user_uuid).sso_login == "jean.dupont@example.com"


def test_edit_user_an_oidc_account_with_a_blank_sso_login_gets_its_id(isolated_admin_client):
    issuer = "https://idp-sso-default.example.com"
    _create_provider(isolated_admin_client, issuer)
    user_uuid = _create_user(isolated_admin_client, "jdupont", auth_type="oidc")

    isolated_admin_client.post(
        f"/admin/users/{user_uuid}/edit",
        data=_edit_user_data("jdupont", auth_type="oidc", oidc_issuer="", sso_login=""),
        follow_redirects=False,
    )

    assert _reloaded_user(user_uuid).sso_login == "jdupont"


def test_edit_user_an_sso_login_already_used_is_reported_and_not_saved(isolated_admin_client):
    issuer = "https://idp-sso-duplicate.example.com"
    _create_provider(isolated_admin_client, issuer)
    _create_user(isolated_admin_client, "jdupont", auth_type="oidc", oidc_issuer="", sso_login="shared@example.com")
    user_uuid = _create_user(isolated_admin_client, "jdupont2", auth_type="oidc")

    response = isolated_admin_client.post(
        f"/admin/users/{user_uuid}/edit",
        data=_edit_user_data("jdupont2", auth_type="oidc", oidc_issuer="", sso_login="Shared@example.com"),
        follow_redirects=False,
    )

    assert response.status_code == 200  # the form is redisplayed, no redirect to the list
    assert "SSO login &#39;Shared@example.com&#39; is already used by &#39;jdupont&#39;" in response.text
    assert _reloaded_user(user_uuid).sso_login == "jdupont2"


def test_edit_user_form_shows_a_linked_account_without_leaking_its_secrets(isolated_admin_client):
    issuer = "https://idp-display.example.com"
    _create_provider(isolated_admin_client, issuer, label="Display IdP")
    user_uuid = _create_user(isolated_admin_client, "sso_display_user", auth_type="oidc")
    _set_oidc_link(isolated_admin_client, user_uuid, _verified_link(issuer, sub="displayed-sub"))

    edit_page = isolated_admin_client.get(f"/admin/users/{user_uuid}/edit").text

    assert "Display IdP" in edit_page
    assert f'value="{issuer}" selected' in edit_page
    assert 'id="sso-link-state"' in edit_page  # the "Linked" icon, removing the link when clicked
    assert re.search(r'id="sso-not-linked"[^>]*hidden', edit_page)
    assert 'id="sso_login" name="sso_login" value="sso_display_user"' in edit_page
    assert "displayed-sub" not in edit_page
    assert "rt-abc" not in edit_page


def test_edit_user_form_shows_an_account_not_linked_yet(isolated_admin_client):
    _create_provider(isolated_admin_client, "https://idp-not-linked.example.com")
    user_uuid = _create_user(isolated_admin_client, "sso_not_linked_user", auth_type="oidc")

    edit_page = isolated_admin_client.get(f"/admin/users/{user_uuid}/edit").text

    assert 'id="sso-link-state"' not in edit_page
    assert not re.search(r'id="sso-not-linked"[^>]*hidden', edit_page)
    assert re.search(r'>SSO login\s*<span class="info-tip"', edit_page)


def test_edit_user_oidc_link_shows_the_issuer_even_if_its_provider_was_deleted(isolated_admin_client):
    """A link whose issuer no longer matches any configured provider must still be visible rather than silently
    disappearing from the dropdown."""
    _create_provider(isolated_admin_client, "https://still-configured.example.com")
    user_uuid = _create_user(isolated_admin_client, "sso_orphan_user")
    _set_oidc_link(isolated_admin_client, user_uuid, _verified_link("https://deleted-idp.example.com"))

    edit_page = isolated_admin_client.get(f"/admin/users/{user_uuid}/edit").text

    assert "https://deleted-idp.example.com (unknown provider)" in edit_page


# ================================================================================
# "Restrict queries to the selected groups" option (User.no_all_group)
# ================================================================================


def _list_row_cells(html: str, username: str) -> list[str]:
    """Text of each cell of the user's row in the list page: edit, select, id, title, auth, admin,
    groups, restriction, then the custom attributes"""
    for row in html.split("<tr>"):
        if f">{username}<" in row:
            return [cell.strip() for cell in re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.DOTALL)]
    raise AssertionError(f"{username} not found in list page")


def test_create_user_with_groups_restriction_saves_it(isolated_admin_client):
    uuid = _create_user(isolated_admin_client, "restricted_user", no_all_group="1")

    edit_page = isolated_admin_client.get(f"/admin/users/{uuid}/edit").text
    assert 'name="no_all_group" value="1" checked' in edit_page

    user = isolated_admin_client.app.state.server.app_ctx.users.find_user_by_uuid(uuid)
    assert user is not None
    assert user.no_all_group is True
    assert "all" not in user.groups


def test_create_user_without_groups_restriction_checkbox_is_not_restricted(isolated_admin_client):
    """An unchecked checkbox sends no field at all: UserForm.no_all_group must fall back to False"""
    uuid = _create_user(isolated_admin_client, "open_user")

    edit_page = isolated_admin_client.get(f"/admin/users/{uuid}/edit").text
    assert 'name="no_all_group" value="1"' in edit_page  # the checkbox itself is rendered
    assert 'name="no_all_group" value="1" checked' not in edit_page

    user = isolated_admin_client.app.state.server.app_ctx.users.find_user_by_uuid(uuid)
    assert user is not None
    assert user.no_all_group is False
    assert "all" in user.groups


def test_edit_user_unchecking_groups_restriction_removes_it(isolated_admin_client):
    uuid = _create_user(isolated_admin_client, "unrestrict_me", no_all_group="1")

    isolated_admin_client.post(
        f"/admin/users/{uuid}/edit",
        data={"username": "unrestrict_me", "display_name": "", "auth_type": "none", "password": ""},
        follow_redirects=False,
    )

    edit_page = isolated_admin_client.get(f"/admin/users/{uuid}/edit").text
    assert 'name="no_all_group" value="1" checked' not in edit_page


def test_users_list_shows_the_groups_restriction(isolated_admin_client):
    _create_user(isolated_admin_client, "restricted_in_list", no_all_group="1")
    _create_user(isolated_admin_client, "open_in_list")

    list_page = isolated_admin_client.get("/admin/users").text

    assert _list_row_cells(list_page, "restricted_in_list")[7] == "Yes"
    assert _list_row_cells(list_page, "open_in_list")[7] == ""


def test_users_list_shows_the_auth_type_and_the_oidc_provider(isolated_admin_client):
    from Pytre_Core.users import OidcLink

    issuer = "https://idp-auth-column.example.com"
    _create_provider(isolated_admin_client, issuer, label="Auth IdP")
    _create_user(isolated_admin_client, "auth_none_user")
    _create_user(isolated_admin_client, "auth_basic_user", auth_type="basic", password="a-password")
    _create_user(isolated_admin_client, "auth_any_user", auth_type="oidc")
    _create_user(isolated_admin_client, "auth_provider_user", auth_type="oidc", oidc_issuer=issuer)
    orphan_uuid = _create_user(isolated_admin_client, "auth_orphan_user", auth_type="oidc")

    users = isolated_admin_client.app.state.server.app_ctx.users
    orphan = users.find_user_by_uuid(orphan_uuid)
    assert orphan is not None
    orphan.oidc_link = OidcLink(issuer="https://deleted-idp.example.com", sub="sub-1")
    orphan.save()

    list_page = isolated_admin_client.get("/admin/users").text

    assert _list_row_cells(list_page, "auth_none_user")[4] == "None"
    assert _list_row_cells(list_page, "auth_basic_user")[4] == "Basic"
    assert _list_row_cells(list_page, "auth_any_user")[4] == "OIDC: Any"
    assert _list_row_cells(list_page, "auth_provider_user")[4] == "OIDC: Auth IdP"
    assert _list_row_cells(list_page, "auth_orphan_user")[4] == "OIDC: unknown"


# ================================================================================
# Audit log
# ================================================================================


def test_create_user_is_audited_with_the_fields_it_sets_and_never_the_password_hash(isolated_admin_client, caplog):
    with caplog.at_level(logging.INFO):
        isolated_admin_client.post(
            "/admin/users/new",
            data={"username": "audited", "display_name": "Audited", "auth_type": "basic", "password": "Pass123456!"},
        )

    [record] = audit_records(caplog, "user.create")
    assert record.levelno == logging.INFO
    assert audit_fields(record)["changes"] == {
        "username": [None, "audited"],
        "display_name": [None, "Audited"],
        "auth_type": [None, "Basic"],
        "password": "changed",
    }
    password_hash = _reloaded_user(_find_uuid(isolated_admin_client.get("/admin/users").text, "audited")).password_hash
    assert password_hash not in record.message
    assert "Pass123456!" not in record.message


def test_create_admin_user_is_audited_as_a_warning(isolated_admin_client, caplog):
    with caplog.at_level(logging.INFO):
        isolated_admin_client.post("/admin/users/new", data=_edit_user_data("new_admin", admin="true"))

    [record] = audit_records(caplog, "user.create")
    assert record.levelno == logging.WARNING
    assert audit_fields(record)["changes"]["admin"] == [None, True]


def test_edit_user_becoming_admin_is_audited_as_a_warning(isolated_admin_client, caplog):
    uuid = _create_user(isolated_admin_client, "promoted")

    with caplog.at_level(logging.INFO):
        isolated_admin_client.post(f"/admin/users/{uuid}/edit", data=_edit_user_data("promoted", admin="true"))

    [record] = audit_records(caplog, "user.update")
    assert record.levelno == logging.WARNING
    assert record.message == (
        f"User 'promoted' updated by admin '{TEST_USERNAME}' from {TESTCLIENT_HOST}: admin false -> true"
    )
    assert audit_fields(record)["changes"] == {"admin": [False, True]}


def test_edit_user_password_is_audited_without_its_value(isolated_admin_client, caplog):
    uuid = _create_user(isolated_admin_client, "secretive", auth_type="basic", password="Pass123456!")

    with caplog.at_level(logging.INFO):
        isolated_admin_client.post(
            f"/admin/users/{uuid}/edit", data=_edit_user_data("secretive", auth_type="basic", password="New123456!")
        )

    [record] = audit_records(caplog, "user.update")
    assert record.levelno == logging.INFO
    assert audit_fields(record)["changes"] == {"password": "changed"}
    assert "New123456!" not in record.message
    assert _reloaded_user(uuid).password_hash not in record.message


def test_edit_user_without_change_is_not_audited(isolated_admin_client, caplog):
    uuid = _create_user(isolated_admin_client, "untouched")
    caplog.clear()

    with caplog.at_level(logging.INFO):
        response = isolated_admin_client.post(
            f"/admin/users/{uuid}/edit", data=_edit_user_data("untouched"), follow_redirects=False
        )

    assert response.status_code == 303
    assert audit_records(caplog) == []


def test_delete_user_is_audited_as_a_warning(isolated_admin_client, caplog):
    uuid = _create_user(isolated_admin_client, "doomed")
    caplog.clear()

    with caplog.at_level(logging.INFO):
        isolated_admin_client.post(f"/admin/users/{uuid}/delete")

    [record] = audit_records(caplog)
    assert record.levelno == logging.WARNING
    assert record.message == f"User 'doomed' deleted by admin '{TEST_USERNAME}' from {TESTCLIENT_HOST}"
    assert audit_fields(record) == {
        "event": "user.delete",
        "actor": TEST_USERNAME,
        "ip": TESTCLIENT_HOST,
        "target": "doomed",
        "changes": None,
    }


# ================================================================================
# Sessions of the client API of a user
# ================================================================================


def _is_active(client, sid: str) -> bool:
    return client.app.state.server.resources.sessions.is_session_active(sid)


def test_edit_user_form_lists_the_active_sessions_of_the_user(isolated_admin_client):
    uuid = _create_user(isolated_admin_client, "carol")
    first, _, _ = start_session(isolated_admin_client, "carol")
    second, _, _ = start_session(isolated_admin_client, "carol")

    page = isolated_admin_client.get(f"/admin/users/{uuid}/edit").text

    assert first.short_id in page and second.short_id in page
    assert f"/admin/users/{uuid}/sessions/{first.sid}/revoke" in page
    assert 'id="revoke-sessions-form"' in page


def test_user_form_tells_that_every_type_can_sign_in_locally(admin_client):
    """Not only a Local account: an admin could otherwise make an account Local just for that, losing its password"""
    page = admin_client.get("/admin/users/new").text

    assert "Basic and OIDC accounts can sign in that way too" in page
    assert "--local-sign-in" in page


def test_edit_user_form_without_session_says_so(isolated_admin_client):
    uuid = _create_user(isolated_admin_client, "carol")

    page = isolated_admin_client.get(f"/admin/users/{uuid}/edit").text

    assert "No active session" in page
    assert 'id="revoke-sessions-form"' not in page


def test_revoke_one_session_of_a_user(isolated_admin_client, caplog):
    uuid = _create_user(isolated_admin_client, "carol")
    lost, _, _ = start_session(isolated_admin_client, "carol")
    kept, _, _ = start_session(isolated_admin_client, "carol")

    with caplog.at_level(logging.INFO):
        url = f"/admin/users/{uuid}/sessions/{lost.sid}/revoke"
        response = isolated_admin_client.post(url, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == f"/admin/users/{uuid}/edit?msg=Session+revoked"
    assert not _is_active(isolated_admin_client, lost.sid)
    assert _is_active(isolated_admin_client, kept.sid)
    [record] = [r for r in audit_records(caplog) if audit_fields(r)["event"] == "user.session.revoke"]
    assert audit_fields(record)["target"] == "carol"
    assert record.getMessage().startswith(f"Session {lost.short_id} of 'carol' revoked by admin '{TEST_USERNAME}'")


def test_revoking_a_session_of_another_user_is_refused(isolated_admin_client):
    """The session in the URL must be one of the user of the URL"""
    uuid = _create_user(isolated_admin_client, "carol")
    bob_session, _, _ = start_session(isolated_admin_client, "bob")

    response = isolated_admin_client.post(f"/admin/users/{uuid}/sessions/{bob_session.sid}/revoke")

    assert "Session no longer active" in response.text
    assert _is_active(isolated_admin_client, bob_session.sid)


def test_revoke_every_session_of_a_user(isolated_admin_client, caplog):
    uuid = _create_user(isolated_admin_client, "carol")
    sessions = [start_session(isolated_admin_client, "carol")[0] for _ in range(2)]
    bob_session, _, _ = start_session(isolated_admin_client, "bob")

    with caplog.at_level(logging.INFO):
        response = isolated_admin_client.post(f"/admin/users/{uuid}/sessions/revoke")

    assert "2 session(s) revoked" in response.text
    assert not any(_is_active(isolated_admin_client, session.sid) for session in sessions)
    assert _is_active(isolated_admin_client, bob_session.sid)
    [record] = [r for r in audit_records(caplog) if audit_fields(r)["event"] == "user.session.revoke_all"]
    assert audit_fields(record)["actor"] == TEST_USERNAME
    assert record.getMessage().startswith(f"2 session(s) of 'carol' revoked by admin '{TEST_USERNAME}'")


def test_delete_user_revokes_their_sessions(isolated_admin_client):
    """Otherwise a new account of the same name would get them"""
    uuid = _create_user(isolated_admin_client, "carol")
    session, _, _ = start_session(isolated_admin_client, "carol")

    isolated_admin_client.post(f"/admin/users/{uuid}/delete")

    assert not _is_active(isolated_admin_client, session.sid)


def test_bulk_delete_revokes_the_sessions_of_each_user(isolated_admin_client):
    uuids = [_create_user(isolated_admin_client, name) for name in ("carol", "dave")]
    sessions = [start_session(isolated_admin_client, name)[0] for name in ("carol", "dave")]

    isolated_admin_client.post("/admin/users/delete", data={"uuids": uuids})

    assert not any(_is_active(isolated_admin_client, session.sid) for session in sessions)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"username": "caroline"}, RevokeReason.USER_RENAMED),
        ({"auth_type": "none"}, RevokeReason.USER_DISABLED),
        ({"auth_type": "oidc"}, RevokeReason.AUTH_CHANGED),
        ({"password": "a-new-password"}, RevokeReason.PASSWORD_CHANGED),
    ],
    ids=["renamed", "disabled", "auth type changed", "new password"],
)
def test_edit_user_ending_the_account_revokes_its_sessions(isolated_admin_client, changes, reason):
    uuid = _create_user(isolated_admin_client, "carol", auth_type="basic", password="a-password")
    session, _, _ = start_session(isolated_admin_client, "carol")

    isolated_admin_client.post(f"/admin/users/{uuid}/edit", data=_edit_user_data("carol", auth_type="basic") | changes)

    assert not _is_active(isolated_admin_client, session.sid)
    assert revoked_reason(isolated_admin_client, session.sid) is reason


def test_edit_user_renamed_and_disabled_revokes_the_sessions_of_both_names(isolated_admin_client):
    """The sessions of the former name are the renamed account's, those of the new name a former account's"""
    uuid = _create_user(isolated_admin_client, "carol", auth_type="basic", password="a-password")
    former, _, _ = start_session(isolated_admin_client, "carol")
    leftover, _, _ = start_session(isolated_admin_client, "caroline")

    isolated_admin_client.post(f"/admin/users/{uuid}/edit", data=_edit_user_data("caroline", auth_type="none"))

    assert revoked_reason(isolated_admin_client, former.sid) is RevokeReason.USER_RENAMED
    assert revoked_reason(isolated_admin_client, leftover.sid) is RevokeReason.USER_DISABLED


def test_edit_user_other_changes_keep_its_sessions(isolated_admin_client):
    uuid = _create_user(isolated_admin_client, "carol", auth_type="basic", password="a-password")
    session, _, _ = start_session(isolated_admin_client, "carol")

    isolated_admin_client.post(
        f"/admin/users/{uuid}/edit", data=_edit_user_data("carol", auth_type="basic", display_name="Carol")
    )

    assert _is_active(isolated_admin_client, session.sid)
