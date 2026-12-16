"""
Integration tests of the tokens of a Local account and of the sessions opened by the local sign-in, whatever the type
of their account (Pytre_Server/routes/client_auth.py): only accepted from the server itself, since these sessions are
opened with no password through the local sign-in channel. The sessions are started directly in the registry, as the
channel does (see tests/integration/test_local_sign_in.py for it).
"""

import logging

import pytest
from fastapi.testclient import TestClient

from Pytre_Core.users import AuthType, User, hash_password
from Pytre_Server.auth_token import TokenType, decode_token
from Pytre_Server.routes.client_auth import job_token
from tests.integration.conftest import TEST_USERNAME
from tests.integration.routes.conftest import client_from, start_session

pytestmark = pytest.mark.integration

LOCAL_USERNAME = "corp.example.com\\alice"


@pytest.fixture
def local_account(isolated_client) -> TestClient:
    """`isolated_client` whose database has the Local account LOCAL_USERNAME"""
    users = isolated_client.app.state.server.app_ctx.users  # create_app()'s
    user = User(users, username=LOCAL_USERNAME, detect_user=False)
    user.auth_type = AuthType.LOCAL
    user.save()
    return isolated_client


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_local_account_tokens_work_from_the_server_itself(local_account):
    local = client_from(local_account, "127.0.0.1")
    _session, refresh_token, access_token = start_session(local, LOCAL_USERNAME)

    assert local.get("/servers", headers=bearer(access_token)).status_code == 200
    assert local.post("/refresh", json={"refresh_token": refresh_token}).status_code == 200


@pytest.mark.parametrize(
    "host, headers",
    [
        pytest.param("192.168.1.20", {}, id="another_machine"),
        pytest.param("127.0.0.1", {"X-Forwarded-For": "192.168.1.20"}, id="through_a_proxy"),
    ],
)
def test_local_account_access_token_is_refused_elsewhere(local_account, caplog, host, headers):
    """A token copied out of the machine: refused, and logged as a warning since it can't be an expiry"""
    _session, _refresh_token, access_token = start_session(local_account, LOCAL_USERNAME)
    elsewhere = client_from(local_account, host)

    with caplog.at_level(logging.INFO):
        response = elsewhere.get("/servers", headers=bearer(access_token) | headers)

    assert response.status_code == 401
    [warning] = [r for r in caplog.records if r.levelno == logging.WARNING and "Local account" in r.getMessage()]
    assert warning.getMessage() == (
        f"Rejected access token for '{LOCAL_USERNAME}': Local account, sent from another machine"
    )


def test_local_account_refresh_token_is_refused_elsewhere(local_account):
    _session, refresh_token, _access_token = start_session(local_account, LOCAL_USERNAME)
    elsewhere = client_from(local_account, "192.168.1.20")

    response = elsewhere.post("/refresh", json={"refresh_token": refresh_token})

    assert response.status_code == 401


def test_local_account_job_token_is_refused_elsewhere(local_account):
    """The execution runs in a process of the client, on the same machine: its job token is held to it too"""
    state = local_account.app.state.server  # create_app()'s
    session, _refresh_token, _access_token = start_session(local_account, LOCAL_USERNAME)
    token = job_token(state, {"sub": LOCAL_USERNAME, "sid": session.sid}, "job-1")

    local = client_from(local_account, "127.0.0.1")
    elsewhere = client_from(local_account, "192.168.1.20")

    assert local.get("/jobs/job-1", headers=bearer(token)).status_code == 404  # signed in, no such job
    assert elsewhere.get("/jobs/job-1", headers=bearer(token)).status_code == 401


def test_other_accounts_tokens_work_from_anywhere(local_account):
    """Only the Local accounts are held to the server's machine"""
    _session, _refresh_token, access_token = start_session(local_account, TEST_USERNAME)
    elsewhere = client_from(local_account, "192.168.1.20")

    assert elsewhere.get("/servers", headers=bearer(access_token)).status_code == 200


def test_local_account_cant_sign_in_with_a_password(local_account):
    """Even with a password hash set on the account: a Local account only signs in through the channel"""
    users = local_account.app.state.server.app_ctx.users  # create_app()'s
    user = User(users, username=LOCAL_USERNAME)
    user.password_hash = hash_password("its-password")
    user.save()

    response = local_account.post("/login", json={"username": LOCAL_USERNAME, "password": "its-password"})

    assert response.status_code == 401


# ================================================================================
# Sessions opened by the local sign-in, whatever the type of the account
# ================================================================================
ELSEWHERE = [
    pytest.param("192.168.1.20", {}, id="another_machine"),
    pytest.param("127.0.0.1", {"X-Forwarded-For": "192.168.1.20"}, id="through_a_proxy"),
]


def test_local_session_tokens_work_from_the_server_itself(isolated_client):
    local = client_from(isolated_client, "127.0.0.1")
    _session, refresh_token, access_token = start_session(local, TEST_USERNAME, local=True)

    assert local.get("/servers", headers=bearer(access_token)).status_code == 200
    assert local.post("/refresh", json={"refresh_token": refresh_token}).status_code == 200


@pytest.mark.parametrize("host, headers", ELSEWHERE)
def test_local_session_access_token_is_refused_elsewhere(isolated_client, caplog, host, headers):
    """A Basic account: its password would be accepted from anywhere, but this session was opened without it"""
    _session, _refresh_token, access_token = start_session(isolated_client, TEST_USERNAME, local=True)
    elsewhere = client_from(isolated_client, host)

    with caplog.at_level(logging.INFO):
        response = elsewhere.get("/servers", headers=bearer(access_token) | headers)

    assert response.status_code == 401
    [warning] = [r for r in caplog.records if r.levelno == logging.WARNING and "local session" in r.getMessage()]
    assert warning.getMessage() == (
        f"Rejected access token for '{TEST_USERNAME}': local session, sent from another machine"
    )


@pytest.mark.parametrize("host, headers", ELSEWHERE)
def test_local_session_refresh_token_is_refused_elsewhere(isolated_client, host, headers):
    _session, refresh_token, _access_token = start_session(isolated_client, TEST_USERNAME, local=True)
    elsewhere = client_from(isolated_client, host)

    response = elsewhere.post("/refresh", json={"refresh_token": refresh_token}, headers=headers)

    assert response.status_code == 401


def test_local_session_job_token_is_refused_elsewhere(isolated_client):
    """Its job token comes from its access token, as POST /jobs gives it"""
    state = isolated_client.app.state.server  # create_app()'s
    _session, _refresh_token, access_token = start_session(isolated_client, TEST_USERNAME, local=True)
    access_claims = decode_token(access_token, state.app_ctx.settings.jwt_secret, TokenType.ACCESS)
    token = job_token(state, access_claims, "job-1")

    local = client_from(isolated_client, "127.0.0.1")
    elsewhere = client_from(isolated_client, "192.168.1.20")

    assert local.get("/jobs/job-1", headers=bearer(token)).status_code == 404  # signed in, no such job
    assert elsewhere.get("/jobs/job-1", headers=bearer(token)).status_code == 401


def test_local_session_stays_on_the_server_once_renewed(isolated_client):
    """The renewed tokens keep the mark of the session"""
    local = client_from(isolated_client, "127.0.0.1")
    _session, refresh_token, _access_token = start_session(local, TEST_USERNAME, local=True)
    renewed = local.post("/refresh", json={"refresh_token": refresh_token}).json()
    elsewhere = client_from(isolated_client, "192.168.1.20")

    assert elsewhere.get("/servers", headers=bearer(renewed["access_token"])).status_code == 401
    assert elsewhere.post("/refresh", json={"refresh_token": renewed["refresh_token"]}).status_code == 401


def test_other_sessions_of_the_same_account_work_from_anywhere(isolated_client):
    """The session signed in with a password isn't held to the server, even with a local one open"""
    start_session(isolated_client, TEST_USERNAME, local=True)
    _session, _refresh_token, access_token = start_session(isolated_client, TEST_USERNAME)
    elsewhere = client_from(isolated_client, "192.168.1.20")

    assert elsewhere.get("/servers", headers=bearer(access_token)).status_code == 200
