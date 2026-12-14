"""
Integration tests for the /admin/sessions routes (Pytre_Server/routes/admin_sessions.py) - the sessions of the client
API of every account, listed and revoked from the web administration.
"""

import asyncio
import logging
import re

import pytest

from Pytre_Server.sessions import RevokeReason, Session
from tests.conftest import audit_fields, audit_records
from tests.integration.conftest import TEST_USERNAME
from tests.integration.routes.conftest import start_session
from tests.resources.build_test_keepass import TEST_USER_TITLE

pytestmark = pytest.mark.integration


def _registry(client):
    return client.app.state.server.resources.sessions


def _revoke(client, session: Session, reason: RevokeReason) -> None:
    asyncio.run(_registry(client).revoke_session(session.sid, reason))


def _is_active(client, sid: str) -> bool:
    return _registry(client).is_session_active(sid)


def _user_uuid(client, username: str) -> str:
    entry = client.app.state.server.app_ctx.users.find_entry_by_username(username)
    return str(entry.uuid)


def _row(page: str, session: Session) -> str:
    """The <tr> of `session` in the rendered list"""
    match = re.search(r"<tr [^>]*>(?:(?!</tr>).)*" + re.escape(session.sid) + r".*?</tr>", page, re.DOTALL)
    assert match is not None, f"no row for session {session.short_id}"
    return match.group(0)


def _cells(row: str) -> list[str]:
    """Text of the cells of `row`, tags removed"""
    return [re.sub(r"<[^>]+>", "", cell).strip() for cell in re.findall(r"<td[^>]*>(.*?)</td>", row, re.DOTALL)]


# ================================================================================
# List
# ================================================================================


def test_sessions_page_requires_admin_session(client):
    response = client.get("/admin/sessions", follow_redirects=False)

    assert response.status_code in (302, 303, 307)
    assert response.headers["location"].startswith("/admin/login")


def test_sessions_page_is_in_the_menu(isolated_admin_client):
    page = isolated_admin_client.get("/admin/users").text

    assert 'href="/admin/sessions">Client Sessions</a>' in page


def test_sessions_page_lists_the_active_and_revoked_sessions_of_every_account(isolated_admin_client):
    client = isolated_admin_client
    active, _, _ = start_session(client, TEST_USERNAME)
    revoked, _, _ = start_session(client, TEST_USERNAME)
    _revoke(client, revoked, RevokeReason.REUSED)

    page = client.get("/admin/sessions").text

    active_row, revoked_row = _row(page, active), _row(page, revoked)
    assert _cells(active_row)[2:5] == [TEST_USERNAME, TEST_USER_TITLE, active.short_id]
    assert f'data-user-uuid="{_user_uuid(client, TEST_USERNAME)}"' in active_row
    assert "Refresh token reused" in _cells(revoked_row)
    assert "Refresh token reused" not in _cells(active_row)


def test_sessions_page_counts_the_active_and_revoked_sessions_of_each_account(isolated_admin_client):
    client = isolated_admin_client
    sessions = [start_session(client, TEST_USERNAME)[0] for _ in range(3)]
    _revoke(client, sessions[0], RevokeReason.ADMIN)
    other, _, _ = start_session(client, "bob")

    page = client.get("/admin/sessions").text

    for session in sessions:  # the counts of the account, on each of its rows
        row = _row(page, session)
        assert 'data-num="2">2</td>' in row  # active
        assert 'data-num="1">1</td>' in row  # revoked
    other_row = _row(page, other)
    assert 'data-num="1">1</td>' in other_row and 'data-num="0">0</td>' in other_row


def test_a_revoked_session_cant_be_selected_nor_revoked_again(isolated_admin_client):
    client = isolated_admin_client
    active, _, _ = start_session(client, TEST_USERNAME)
    revoked, _, _ = start_session(client, TEST_USERNAME)
    _revoke(client, revoked, RevokeReason.ADMIN)

    page = client.get("/admin/sessions").text

    assert f'name="sids" value="{revoked.sid}" disabled' in _row(page, revoked)
    assert "revokeOne(" not in _row(page, revoked)
    assert f'name="sids" value="{active.sid}">' in _row(page, active)
    assert f"revokeOne(event, '{active.sid}'" in _row(page, active)


def test_a_session_of_an_account_that_no_longer_exists_has_no_account_to_open(isolated_admin_client):
    """Its row stays listed, clicking it says the account doesn't exist anymore"""
    ghost, _, _ = start_session(isolated_admin_client, "ghost")

    page = isolated_admin_client.get("/admin/sessions").text

    row = _row(page, ghost)
    assert 'data-user-uuid=""' in row
    assert _cells(row)[2:4] == ["ghost", ""]
    assert "doesn't exist anymore" in page


def test_sessions_page_without_session_says_so(isolated_admin_client):
    page = isolated_admin_client.get("/admin/sessions").text

    assert "No active or revoked session" in page


# ================================================================================
# Revocation
# ================================================================================


def test_revoke_the_selected_sessions(isolated_admin_client, caplog):
    client = isolated_admin_client
    first, _, _ = start_session(client, TEST_USERNAME)
    second, _, _ = start_session(client, "bob")
    kept, _, _ = start_session(client, TEST_USERNAME)

    with caplog.at_level(logging.INFO):
        response = client.post(
            "/admin/sessions/revoke", data={"sids": [first.sid, second.sid]}, follow_redirects=False
        )

    assert response.status_code == 303
    assert response.headers["location"] == "/admin/sessions?msg=2+session(s)+revoked"
    assert not _is_active(client, first.sid) and not _is_active(client, second.sid)
    assert _is_active(client, kept.sid)
    records = [r for r in audit_records(caplog) if audit_fields(r)["event"] == "user.session.revoke"]
    assert sorted(audit_fields(r)["target"] for r in records) == sorted([TEST_USERNAME, "bob"])
    assert all(audit_fields(r)["actor"] == TEST_USERNAME for r in records)
    assert all(f"revoked by admin '{TEST_USERNAME}'" in r.getMessage() for r in records)


def test_revoke_skips_a_session_already_revoked_or_unknown(isolated_admin_client, caplog):
    """A session revoked meanwhile, by another admin or a reuse of its token, is left as is: not audited again"""
    client = isolated_admin_client
    active, _, _ = start_session(client, TEST_USERNAME)
    revoked, _, _ = start_session(client, TEST_USERNAME)
    _revoke(client, revoked, RevokeReason.REUSED)

    with caplog.at_level(logging.INFO):
        response = client.post("/admin/sessions/revoke", data={"sids": [active.sid, revoked.sid, "unknown"]})

    assert "1 session(s) revoked" in response.text
    assert not _is_active(client, active.sid)
    [record] = [r for r in audit_records(caplog) if audit_fields(r)["event"] == "user.session.revoke"]
    assert active.short_id in record.getMessage()
    page = client.get("/admin/sessions").text
    assert "Refresh token reused" in _cells(_row(page, revoked))  # its reason unchanged


def test_revoke_without_any_selected_session_revokes_nothing(isolated_admin_client):
    session, _, _ = start_session(isolated_admin_client, TEST_USERNAME)

    response = isolated_admin_client.post("/admin/sessions/revoke", data={})

    assert "0 session(s) revoked" in response.text
    assert _is_active(isolated_admin_client, session.sid)
