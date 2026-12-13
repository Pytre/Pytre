"""
Integration tests for the /admin/servers routes (Pytre_Server/routes/admin_servers.py) - list,
create, edit, delete. Uses `isolated_admin_client` for anything that writes to the KeePass database.
"""

import logging
import re
from unittest.mock import AsyncMock, Mock

import pytest

from Pytre_Server.server_state import _DriverEntry
from tests.conftest import audit_fields, audit_records
from tests.integration.conftest import TEST_USERNAME
from tests.integration.routes.conftest import TESTCLIENT_HOST

pytestmark = pytest.mark.integration


def _find_uuid(html: str, server_id: str) -> str:
    """Extracts a server's edit-link uuid from the rendered list page, by scanning the row that
    contains its id."""
    for row in html.split("<tr>"):
        if f">{server_id}<" in row:
            match = re.search(r"/admin/servers/([0-9a-f-]+)/edit", row)
            assert match is not None
            return match.group(1)
    raise AssertionError(f"{server_id} not found in list page")


def _type_options(html: str) -> dict[str, str]:
    """Attributes of each option of the server type <select>, by option value."""
    select = re.search(r'<select id="type"[^>]*>(.*?)</select>', html, re.DOTALL)
    assert select is not None, "type select not found"
    options = {}
    for attrs in re.findall(r"<option(.*?)>", select.group(1), re.DOTALL):
        value = re.search(r'value="([^"]*)"', attrs)
        assert value is not None
        options[value.group(1)] = attrs
    return options


def _selected_type(html: str) -> str:
    [selected] = [value for value, attrs in _type_options(html).items() if re.search(r"\bselected\b", attrs)]
    return selected


def test_servers_list_renders_empty(admin_client):
    response = admin_client.get("/admin/servers")
    assert response.status_code == 200
    assert "<table" in response.text


def test_servers_list_shows_existing_server(admin_client):
    response = admin_client.get("/admin/servers")
    assert response.status_code == 200
    assert "test" in response.text


def test_create_server_succeeds_and_appears_in_list(isolated_admin_client):
    response = isolated_admin_client.post(
        "/admin/servers/new",
        data={
            "id": "new_server",
            "description": "New Server",
            "login": "sa",
            "password": "s3cret!",
            "type": "SQL Server",
            "charset": "UTF-8",
            "database": "master",
            "host": "127.0.0.1",
            "port": "1433",
            "server": "",
            "login_timeout": "60",
            "timeout": "300",
            "groups": ["sales", "it", "ops"],
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/servers?msg=Server+saved"

    list_page = isolated_admin_client.get("/admin/servers")
    assert "new_server" in list_page.text
    assert "New Server" in list_page.text
    assert "it" in list_page.text and "ops" in list_page.text


def test_create_server_is_logged_with_the_admin_username(isolated_admin_client, caplog):
    with caplog.at_level(logging.INFO):
        isolated_admin_client.post(
            "/admin/servers/new",
            data={
                "id": "logged_server",
                "description": "",
                "login": "",
                "password": "",
                "type": "SQL Server",
                "login_timeout": "60",
                "timeout": "300",
            },
        )

    [record] = audit_records(caplog, "server.create")
    assert record.levelno == logging.INFO
    assert record.message.startswith(
        f"Server 'logged_server' created by admin '{TEST_USERNAME}' from {TESTCLIENT_HOST}"
    )
    assert audit_fields(record)["actor"] == TEST_USERNAME
    assert audit_fields(record)["target"] == "logged_server"


def test_create_server_round_trip_keeps_each_field_distinct(isolated_admin_client):
    """Regression test for a decimal shift bug found in review: _save_server() used to bind its
    positional arguments to the wrong parameters, silently scrambling id/login/password/type/
    charset/database/host/port/server into each other's slots. Every field here has a distinct,
    unmistakable value so any such shift would be caught."""
    data = {
        "id": "roundtrip_srv",
        "description": "DESC_VAL",
        "login": "LOGIN_VAL",
        "password": "PWD_VAL",
        "type": "PostgreSQL",
        "charset": "CHARSET_VAL",
        "database": "DATABASE_VAL",
        "host": "HOST_VAL",
        "port": "PORT_VAL",
        "server": "SERVER_VAL",
        "login_timeout": "42",
        "timeout": "99",
    }
    response = isolated_admin_client.post("/admin/servers/new", data=data, follow_redirects=False)
    assert response.status_code == 303

    list_page = isolated_admin_client.get("/admin/servers")
    uuid = _find_uuid(list_page.text, "roundtrip_srv")
    edit_page = isolated_admin_client.get(f"/admin/servers/{uuid}/edit").text

    for field in ("description", "login", "host", "port", "database", "server", "charset", "login_timeout", "timeout"):
        match = re.search(rf'id="{field}"[^>]*value="([^"]*)"', edit_page)
        assert match is not None, f"{field} input not found"
        assert match.group(1) == data[field], f"{field} did not round-trip correctly: got {match.group(1)!r}"
    assert _selected_type(edit_page) == "PostgreSQL"


def test_create_server_trust_certificate_checkbox_round_trips(isolated_admin_client):
    base_data = {
        "id": "trust_srv",
        "description": "",
        "login": "sa",
        "password": "pwd",
        "type": "SQL Server",
        "login_timeout": "60",
        "timeout": "300",
    }

    response = isolated_admin_client.post(
        "/admin/servers/new", data={**base_data, "trust_certificate": "1"}, follow_redirects=False
    )
    assert response.status_code == 303

    list_page = isolated_admin_client.get("/admin/servers")
    uuid = _find_uuid(list_page.text, "trust_srv")
    edit_page = isolated_admin_client.get(f"/admin/servers/{uuid}/edit").text
    checkbox = re.search(r'<input[^>]*id="trust_certificate"[^>]*>', edit_page)
    assert checkbox is not None
    assert "checked" in checkbox.group(0)

    # unchecking it (box simply absent from the submitted form) must persist as False
    response = isolated_admin_client.post(f"/admin/servers/{uuid}/edit", data=base_data, follow_redirects=False)
    assert response.status_code == 303

    edit_page = isolated_admin_client.get(f"/admin/servers/{uuid}/edit").text
    checkbox = re.search(r'<input[^>]*id="trust_certificate"[^>]*>', edit_page)
    assert checkbox is not None
    assert "checked" not in checkbox.group(0)


def test_create_server_blank_id_reports_error(isolated_admin_client):
    """ServerForm accepts an empty string (a required Form(...) parameter would have been treated as
    missing and answered with a 422), so the request reaches Server.save() and its own blank-id
    check - the form is re-rendered with that message."""
    response = isolated_admin_client.post(
        "/admin/servers/new",
        data={
            "id": "",
            "description": "",
            "login": "",
            "password": "",
            "type": "SQL Server",
            "login_timeout": "60",
            "timeout": "300",
        },
    )
    assert response.status_code == 200
    match = re.search(r'<p class="error form-error">(.*?)</p>', response.text)
    assert match is not None
    assert "must have an id" in match.group(1)


def test_create_server_duplicate_id_reports_error(isolated_admin_client):
    isolated_admin_client.post(
        "/admin/servers/new",
        data={
            "id": "dup_server",
            "description": "",
            "login": "",
            "password": "",
            "type": "SQL Server",
            "login_timeout": "60",
            "timeout": "300",
        },
        follow_redirects=False,
    )

    response = isolated_admin_client.post(
        "/admin/servers/new",
        data={
            "id": "dup_server",
            "description": "Second",
            "login": "",
            "password": "",
            "type": "SQL Server",
            "login_timeout": "60",
            "timeout": "300",
        },
    )
    assert response.status_code == 200
    assert "<form" in response.text  # re-rendered form, not a redirect
    match = re.search(r'<p class="error form-error">(.*?)</p>', response.text)
    assert match is not None
    assert "dup_server" in match.group(1)


def test_edit_server_updates_fields(isolated_admin_client):
    isolated_admin_client.post(
        "/admin/servers/new",
        data={
            "id": "edit_me",
            "description": "Before",
            "login": "",
            "password": "",
            "type": "SQL Server",
            "login_timeout": "60",
            "timeout": "300",
        },
        follow_redirects=False,
    )
    list_page = isolated_admin_client.get("/admin/servers")
    uuid = _find_uuid(list_page.text, "edit_me")

    response = isolated_admin_client.post(
        f"/admin/servers/{uuid}/edit",
        data={
            "id": "edit_me",
            "description": "After",
            "login": "sa",
            "password": "new-pwd",  # the type and host change: the password must be entered again
            "type": "PostgreSQL",
            "host": "newhost",
            "login_timeout": "60",
            "timeout": "300",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303

    edit_page = isolated_admin_client.get(f"/admin/servers/{uuid}/edit")
    assert 'value="After"' in edit_page.text
    assert 'value="newhost"' in edit_page.text
    assert _selected_type(edit_page.text) == "PostgreSQL"


def test_server_form_tells_which_types_verify_the_certificate(admin_client):
    """The form disables the certificate checkbox, with a "not supported" note, for a type that can't
    verify it (pymssql)."""
    html = admin_client.get("/admin/servers/new").text

    options = _type_options(html)
    assert 'data-verifies-certificate="false"' in options["SQL Server"]
    assert 'data-verifies-certificate="true"' in options["PostgreSQL"]
    assert re.search(r'<span id="trust-unsupported"[^>]*\bhidden\b[^>]*>[^<]*not supported', html)


def test_server_form_keeps_the_trust_value_while_its_checkbox_is_disabled(admin_client):
    """A disabled checkbox isn't sent: a hidden field of the same name sends the saved value instead,
    enabled by the form's script only then - disabled when the page loads."""
    html = admin_client.get("/admin/servers/new").text

    kept = re.search(r'<input[^>]*id="trust-kept"[^>]*>', html)
    assert kept is not None
    assert 'type="hidden"' in kept.group(0)
    assert 'name="trust_certificate"' in kept.group(0)
    assert 'value="1"' in kept.group(0)
    assert re.search(r"\bdisabled\b", kept.group(0))


def test_edit_server_preserves_password_when_field_left_blank(isolated_admin_client):
    """Regression: _save_server() used to unconditionally overwrite the password from the form,
    so leaving the field blank on edit (the normal case - the form never redisplays a stored
    password) silently blanked out a real, already-configured password."""
    isolated_admin_client.post(
        "/admin/servers/new",
        data={
            "id": "keep_pwd",
            "description": "",
            "login": "sa",
            "password": "s3cret!",
            "type": "SQL Server",
            "login_timeout": "60",
            "timeout": "300",
        },
        follow_redirects=False,
    )
    list_page = isolated_admin_client.get("/admin/servers")
    uuid = _find_uuid(list_page.text, "keep_pwd")

    response = isolated_admin_client.post(
        f"/admin/servers/{uuid}/edit",
        data={
            "id": "keep_pwd",
            "description": "Updated",
            "login": "sa",
            "password": "",
            "type": "SQL Server",
            "login_timeout": "60",
            "timeout": "300",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303

    from Pytre_Core.context import AppContext

    app_ctx = AppContext(master_key="password")
    server = app_ctx.servers.find_server_by_uuid(uuid)
    assert server is not None
    assert server.password == "s3cret!"


def test_edit_unknown_uuid_redirects_to_list_with_error(isolated_admin_client):
    response = isolated_admin_client.get(
        "/admin/servers/00000000-0000-0000-0000-000000000000/edit", follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/servers?error=Server+not+found"


def test_delete_single_server(isolated_admin_client):
    isolated_admin_client.post(
        "/admin/servers/new",
        data={
            "id": "delete_me",
            "description": "",
            "login": "",
            "password": "",
            "type": "SQL Server",
            "login_timeout": "60",
            "timeout": "300",
        },
        follow_redirects=False,
    )
    list_page = isolated_admin_client.get("/admin/servers")
    uuid = _find_uuid(list_page.text, "delete_me")

    response = isolated_admin_client.post(f"/admin/servers/{uuid}/delete", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/servers?msg=Server+deleted"

    list_page_after = isolated_admin_client.get("/admin/servers")
    assert "delete_me" not in list_page_after.text


def test_delete_unknown_uuid_redirects_with_error(isolated_admin_client):
    response = isolated_admin_client.post(
        "/admin/servers/00000000-0000-0000-0000-000000000000/delete", follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/servers?error=Server+not+found"


def test_delete_single_server_is_logged_with_the_admin_username(isolated_admin_client, caplog):
    isolated_admin_client.post(
        "/admin/servers/new",
        data={
            "id": "delete_me_logged",
            "description": "",
            "login": "",
            "password": "",
            "type": "SQL Server",
            "login_timeout": "60",
            "timeout": "300",
        },
    )
    list_page = isolated_admin_client.get("/admin/servers")
    uuid = _find_uuid(list_page.text, "delete_me_logged")

    with caplog.at_level(logging.INFO):
        isolated_admin_client.post(f"/admin/servers/{uuid}/delete")

    assert any(f"Server 'delete_me_logged' deleted by admin '{TEST_USERNAME}'" in r.message for r in caplog.records)


def test_bulk_delete_removes_all_selected(isolated_admin_client):
    for server_id in ("bulk_a", "bulk_b"):
        isolated_admin_client.post(
            "/admin/servers/new",
            data={
                "id": server_id,
                "description": "",
                "login": "",
                "password": "",
                "type": "SQL Server",
                "login_timeout": "60",
                "timeout": "300",
            },
            follow_redirects=False,
        )
    list_page = isolated_admin_client.get("/admin/servers")
    uuid_a = _find_uuid(list_page.text, "bulk_a")
    uuid_b = _find_uuid(list_page.text, "bulk_b")

    response = isolated_admin_client.post(
        "/admin/servers/delete", data={"uuids": [uuid_a, uuid_b]}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/servers?msg=2+server(s)+deleted"

    list_page_after = isolated_admin_client.get("/admin/servers")
    assert "bulk_a" not in list_page_after.text
    assert "bulk_b" not in list_page_after.text


def test_bulk_delete_is_logged_per_server_with_the_admin_username(isolated_admin_client, caplog):
    for server_id in ("bulk_log_a", "bulk_log_b"):
        isolated_admin_client.post(
            "/admin/servers/new",
            data={
                "id": server_id,
                "description": "",
                "login": "",
                "password": "",
                "type": "SQL Server",
                "login_timeout": "60",
                "timeout": "300",
            },
        )
    list_page = isolated_admin_client.get("/admin/servers")
    uuid_a = _find_uuid(list_page.text, "bulk_log_a")
    uuid_b = _find_uuid(list_page.text, "bulk_log_b")

    with caplog.at_level(logging.INFO):
        isolated_admin_client.post("/admin/servers/delete", data={"uuids": [uuid_a, uuid_b]})

    records = audit_records(caplog, "server.delete")
    assert [r.message for r in records] == [
        f"Server 'bulk_log_a' deleted by admin '{TEST_USERNAME}' from {TESTCLIENT_HOST}",
        f"Server 'bulk_log_b' deleted by admin '{TEST_USERNAME}' from {TESTCLIENT_HOST}",
    ]
    assert all(r.levelno == logging.WARNING for r in records)


def test_bulk_delete_reports_partial_failure(isolated_admin_client):
    isolated_admin_client.post(
        "/admin/servers/new",
        data={
            "id": "bulk_real",
            "description": "",
            "login": "",
            "password": "",
            "type": "SQL Server",
            "login_timeout": "60",
            "timeout": "300",
        },
        follow_redirects=False,
    )
    list_page = isolated_admin_client.get("/admin/servers")
    uuid_real = _find_uuid(list_page.text, "bulk_real")
    fake_uuid = "00000000-0000-0000-0000-000000000000"

    response = isolated_admin_client.post(
        "/admin/servers/delete", data={"uuids": [uuid_real, fake_uuid]}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/servers?msg=1+server(s)+deleted,+1+error(s)"


# ------------------------------------------------------------------------------------------
# Reload
# ------------------------------------------------------------------------------------------
def test_reload_servers_redirects_to_the_list(isolated_admin_client):
    """Post/Redirect/Get: the browser must land back on a GET-able URL, never stay parked on
    this POST-only one (a page refresh there would resubmit the POST)."""
    response = isolated_admin_client.post("/admin/servers/reload", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/admin/servers?msg=")

    response = isolated_admin_client.get(response.headers["location"])
    assert "Servers reloaded (0 connection(s) reset)" in response.text


def test_reload_servers_reports_a_failed_reload(isolated_admin_client, monkeypatch):
    """Only the explicit reload=True call fails - the fallback re-render right after (which
    calls get_all_servers() with its reload=False default) must still succeed so the error
    page itself can be shown."""
    from Pytre_Core.servers import Servers

    original = Servers.get_all_servers

    def _raise_on_reload(self, reload=False, grp_filter=None):
        if reload:
            raise RuntimeError("boom")
        return original(self, reload=reload, grp_filter=grp_filter)

    monkeypatch.setattr(Servers, "get_all_servers", _raise_on_reload)

    response = isolated_admin_client.post("/admin/servers/reload")

    assert response.status_code == 200
    assert "Reload failed: boom" in response.text


def test_reload_servers_picks_up_a_change_made_outside_the_webui(isolated_admin_client):
    """A KeePass edit made through an independent Servers instance (e.g. the desktop client,
    or a direct KeePass edit) isn't visible to the already-running app until an explicit reload -
    servers_list()'s default get_all_servers() call doesn't reload from disk on its own."""
    isolated_admin_client.post(
        "/admin/servers/new",
        data={
            "id": "outside_edit",
            "description": "Before",
            "login": "",
            "password": "",
            "type": "SQL Server",
            "login_timeout": "60",
            "timeout": "300",
        },
        follow_redirects=False,
    )

    from Pytre_Core.context import AppContext

    other_app_ctx = AppContext(master_key="password")
    server = other_app_ctx.servers.servers_dict["outside_edit"]
    server.description = "Changed outside the webui"
    server.save()

    stale_page = isolated_admin_client.get("/admin/servers")
    assert "Changed outside the webui" not in stale_page.text

    isolated_admin_client.post("/admin/servers/reload")

    fresh_page = isolated_admin_client.get("/admin/servers")
    assert "Changed outside the webui" in fresh_page.text


def test_save_server_resets_the_cached_connection_for_that_server(isolated_admin_client):
    isolated_admin_client.post(
        "/admin/servers/new",
        data={
            "id": "edit_conn",
            "description": "Before",
            "login": "",
            "password": "",
            "type": "SQL Server",
            "login_timeout": "60",
            "timeout": "300",
        },
        follow_redirects=False,
    )
    list_page = isolated_admin_client.get("/admin/servers")
    uuid = _find_uuid(list_page.text, "edit_conn")

    fake_driver = Mock()
    fake_driver.disconnect = AsyncMock()
    resources = isolated_admin_client.app.state.server.resources
    resources.driver_entries["edit_conn"] = _DriverEntry(driver=fake_driver)

    isolated_admin_client.post(
        f"/admin/servers/{uuid}/edit",
        data={
            "id": "edit_conn",
            "description": "After",
            "login": "",
            "password": "",
            "type": "SQL Server",
            "login_timeout": "60",
            "timeout": "300",
        },
        follow_redirects=False,
    )

    assert "edit_conn" not in resources.driver_entries


# ================================================================================
# Max concurrency
# ================================================================================

_CONCURRENCY_FORM = {
    "id": "conc_srv",
    "description": "",
    "login": "",
    "password": "",
    "type": "SQL Server",
    "login_timeout": "60",
    "timeout": "300",
}


def _max_concurrency_input(html: str) -> str:
    field = re.search(r'<input[^>]*id="max_concurrency"[^>]*>', html)
    assert field is not None, "max_concurrency input not found"
    return field.group(0)


def test_new_server_form_proposes_the_default_max_concurrency(admin_client):
    assert 'value="30"' in _max_concurrency_input(admin_client.get("/admin/servers/new").text)


def test_max_concurrency_round_trips_through_the_form(isolated_admin_client):
    isolated_admin_client.post("/admin/servers/new", data={**_CONCURRENCY_FORM, "max_concurrency": "7"})
    uuid = _find_uuid(isolated_admin_client.get("/admin/servers").text, "conc_srv")

    edit_page = isolated_admin_client.get(f"/admin/servers/{uuid}/edit").text

    assert 'value="7"' in _max_concurrency_input(edit_page)


def test_create_server_refuses_a_max_concurrency_below_one(isolated_admin_client):
    response = isolated_admin_client.post("/admin/servers/new", data={**_CONCURRENCY_FORM, "max_concurrency": "0"})

    assert response.status_code == 200
    assert "max_concurrency doit être d&#39;au moins 1 : 0" in response.text
    assert ">conc_srv<" not in isolated_admin_client.get("/admin/servers").text


def test_saved_max_concurrency_applies_to_the_next_executions_at_once(isolated_admin_client):
    """The server executions look up is replaced, and its driver dropped: the next one is built with the new value"""
    isolated_admin_client.post("/admin/servers/new", data=_CONCURRENCY_FORM)
    uuid = _find_uuid(isolated_admin_client.get("/admin/servers").text, "conc_srv")
    state = isolated_admin_client.app.state.server
    fake_driver = Mock()
    fake_driver.disconnect = AsyncMock()
    state.resources.driver_entries["conc_srv"] = _DriverEntry(driver=fake_driver)

    isolated_admin_client.post(f"/admin/servers/{uuid}/edit", data={**_CONCURRENCY_FORM, "max_concurrency": "7"})

    assert state.app_ctx.servers.servers_dict["conc_srv"].max_concurrency == 7
    assert "conc_srv" not in state.resources.driver_entries


def test_delete_server_resets_the_cached_connection_for_that_server(isolated_admin_client):
    isolated_admin_client.post(
        "/admin/servers/new",
        data={
            "id": "delete_conn",
            "description": "",
            "login": "",
            "password": "",
            "type": "SQL Server",
            "login_timeout": "60",
            "timeout": "300",
        },
        follow_redirects=False,
    )
    list_page = isolated_admin_client.get("/admin/servers")
    uuid = _find_uuid(list_page.text, "delete_conn")

    fake_driver = Mock()
    fake_driver.disconnect = AsyncMock()
    resources = isolated_admin_client.app.state.server.resources
    resources.driver_entries["delete_conn"] = _DriverEntry(driver=fake_driver)

    isolated_admin_client.post(f"/admin/servers/{uuid}/delete", follow_redirects=False)

    assert "delete_conn" not in resources.driver_entries


def test_bulk_delete_resets_cached_connections_for_each_deleted_server(isolated_admin_client):
    for server_id in ("bulk_conn_a", "bulk_conn_b"):
        isolated_admin_client.post(
            "/admin/servers/new",
            data={
                "id": server_id,
                "description": "",
                "login": "",
                "password": "",
                "type": "SQL Server",
                "login_timeout": "60",
                "timeout": "300",
            },
            follow_redirects=False,
        )
    list_page = isolated_admin_client.get("/admin/servers")
    uuid_a = _find_uuid(list_page.text, "bulk_conn_a")
    uuid_b = _find_uuid(list_page.text, "bulk_conn_b")

    resources = isolated_admin_client.app.state.server.resources
    for server_id in ("bulk_conn_a", "bulk_conn_b"):
        fake_driver = Mock()
        fake_driver.disconnect = AsyncMock()
        resources.driver_entries[server_id] = _DriverEntry(driver=fake_driver)

    isolated_admin_client.post("/admin/servers/delete", data={"uuids": [uuid_a, uuid_b]}, follow_redirects=False)

    assert "bulk_conn_a" not in resources.driver_entries
    assert "bulk_conn_b" not in resources.driver_entries


# ================================================================================
# A target change needs the password
# ================================================================================

_TARGET_FORM = {
    "id": "target_srv",
    "description": "",
    "login": "sa",
    "password": "s3cret!",
    "type": "SQL Server",
    "host": "db.example.com",
    "port": "1433",
    "server": "",
    "login_timeout": "60",
    "timeout": "300",
}


def _create_target_server(client) -> str:
    """Creates target_srv with a password, returns its uuid."""
    client.post("/admin/servers/new", data=_TARGET_FORM, follow_redirects=False)
    return _find_uuid(client.get("/admin/servers").text, "target_srv")


def _stored(uuid: str):
    from Pytre_Core.context import AppContext

    server = AppContext(master_key="password").servers.find_server_by_uuid(uuid)
    assert server is not None
    return server


@pytest.mark.parametrize(
    "change",
    [
        {"host": "attacker.example.com"},
        {"port": "1434"},
        {"server": "OTHER"},
        {"type": "PostgreSQL"},
        {"trust_certificate": "1"},
    ],
    ids=["host", "port", "instance", "type", "certificate"],
)
def test_edit_server_refuses_a_target_change_without_the_password(isolated_admin_client, change):
    uuid = _create_target_server(isolated_admin_client)

    response = isolated_admin_client.post(
        f"/admin/servers/{uuid}/edit", data={**_TARGET_FORM, "password": "", **change}, follow_redirects=False
    )

    assert response.status_code == 200  # the form again, nothing saved
    assert "requires entering its password again" in response.text
    stored = _stored(uuid)
    assert (stored.host, stored.port, stored.password) == ("db.example.com", "1433", "s3cret!")


def test_edit_server_refusal_redisplays_what_was_submitted(isolated_admin_client):
    uuid = _create_target_server(isolated_admin_client)

    response = isolated_admin_client.post(
        f"/admin/servers/{uuid}/edit", data={**_TARGET_FORM, "password": "", "host": "new.example.com"}
    )

    assert 'value="new.example.com"' in response.text  # the admin only has to add the password


def test_edit_server_refusal_is_logged_as_a_warning(isolated_admin_client, caplog):
    uuid = _create_target_server(isolated_admin_client)

    with caplog.at_level(logging.INFO):
        isolated_admin_client.post(
            f"/admin/servers/{uuid}/edit", data={**_TARGET_FORM, "password": "", "host": "attacker.example.com"}
        )

    [record] = audit_records(caplog, "server.update.failed")
    assert record.levelno == logging.WARNING
    assert record.message.startswith(
        f"Target change of server 'target_srv' without its password refused for admin '{TEST_USERNAME}' from "
    )
    assert audit_fields(record)["changes"]["host"] == ["db.example.com", "attacker.example.com"]
    assert audit_records(caplog, "server.update") == []


def test_edit_server_accepts_a_target_change_with_the_password(isolated_admin_client):
    uuid = _create_target_server(isolated_admin_client)

    response = isolated_admin_client.post(
        f"/admin/servers/{uuid}/edit",
        data={**_TARGET_FORM, "password": "n3w", "host": "new.example.com"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert (_stored(uuid).host, _stored(uuid).password) == ("new.example.com", "n3w")


def test_edit_server_accepts_the_same_target_without_the_password(isolated_admin_client):
    """Host and instance are compared case-insensitively, and the other fields aren't part of the target."""
    uuid = _create_target_server(isolated_admin_client)

    response = isolated_admin_client.post(
        f"/admin/servers/{uuid}/edit",
        data={**_TARGET_FORM, "password": "", "host": "DB.Example.com", "database": "other", "login": "other"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert _stored(uuid).password == "s3cret!"


# ================================================================================
# Audit log
# ================================================================================

_EDIT_FORM = {**_TARGET_FORM, "password": "", "charset": "UTF-8"}  # the charset the form shows once saved


def test_edit_server_is_audited_with_what_changed(isolated_admin_client, caplog):
    uuid = _create_target_server(isolated_admin_client)
    caplog.clear()

    with caplog.at_level(logging.INFO):
        isolated_admin_client.post(f"/admin/servers/{uuid}/edit", data={**_EDIT_FORM, "description": "ERP"})

    [record] = audit_records(caplog)
    assert record.levelno == logging.INFO
    assert record.message == (
        f"Server 'target_srv' updated by admin '{TEST_USERNAME}' from {TESTCLIENT_HOST}: description \"\" -> \"ERP\""
    )
    assert audit_fields(record)["event"] == "server.update"


def test_edit_server_target_is_audited_as_a_warning_without_the_password(isolated_admin_client, caplog):
    """The stored SQL credentials go to the target: changing it is worth a warning"""
    uuid = _create_target_server(isolated_admin_client)

    with caplog.at_level(logging.INFO):
        isolated_admin_client.post(
            f"/admin/servers/{uuid}/edit", data={**_EDIT_FORM, "host": "db2.example.com", "password": "n3w-s3cret"}
        )

    [record] = audit_records(caplog, "server.update")
    assert record.levelno == logging.WARNING
    assert audit_fields(record)["changes"] == {"host": ["db.example.com", "db2.example.com"], "password": "changed"}
    assert "n3w-s3cret" not in record.message
    assert "s3cret!" not in record.message


def test_edit_server_without_change_is_not_audited(isolated_admin_client, caplog):
    uuid = _create_target_server(isolated_admin_client)
    caplog.clear()

    with caplog.at_level(logging.INFO):
        response = isolated_admin_client.post(f"/admin/servers/{uuid}/edit", data=_EDIT_FORM, follow_redirects=False)

    assert response.status_code == 303
    assert audit_records(caplog) == []


def test_create_server_is_audited_without_its_password(isolated_admin_client, caplog):
    with caplog.at_level(logging.INFO):
        isolated_admin_client.post("/admin/servers/new", data=_TARGET_FORM)

    [record] = audit_records(caplog, "server.create")
    assert audit_fields(record)["changes"]["password"] == "changed"
    assert audit_fields(record)["changes"]["host"] == [None, "db.example.com"]
    assert "s3cret!" not in record.message


def test_delete_server_is_audited_as_a_warning(isolated_admin_client, caplog):
    uuid = _create_target_server(isolated_admin_client)
    caplog.clear()

    with caplog.at_level(logging.INFO):
        isolated_admin_client.post(f"/admin/servers/{uuid}/delete")

    [record] = audit_records(caplog)
    assert record.levelno == logging.WARNING
    assert record.message == f"Server 'target_srv' deleted by admin '{TEST_USERNAME}' from {TESTCLIENT_HOST}"
    assert audit_fields(record)["event"] == "server.delete"
