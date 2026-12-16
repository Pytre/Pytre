"""
Tests for Pytre_Server/local_sign_in.py: a real channel of this machine and the real sessions registry, on a copy of
the test database. The account the server sees is the one running the tests.
"""

import asyncio
import logging
import shutil
import sys
from collections.abc import Awaitable, Callable

import pytest
from fastapi import FastAPI

import Pytre_Core.kee as kee_module
import Pytre_Server.local_sign_in as local_sign_in_module
from Pytre_Core.local_channel import request_local_session
from Pytre_Core.local_channel_protocol import LocalSignInError, LocalSignInRefusedError, SignInErrorCode
from Pytre_Core.users import AuthType, User, Users
from Pytre_Server.app import create_app
from Pytre_Server.auth_token import TokenType, decode_token, opened_locally
from Pytre_Server.local_sign_in import DOMAIN_SEPARATOR, LOCAL_ADDRESS, LocalSignIn
from tests.conftest import audit_fields, audit_records
from tests.integration.conftest import TEST_DB_PASSWORD, TEST_DB_PATH

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        sys.platform != "win32" and not sys.platform.startswith("linux"), reason="no local sign-in channel"
    ),
]

ACCOUNT = Users.get_current_username()  # what the channel tells the server
DOMAIN_ACCOUNT = "corp.example.com\\alice"  # as the system names a domain account
MACHINE_ACCOUNT = "admin"  # as the system names an account of the machine, or any account on Linux


@pytest.fixture
def app(monkeypatch, tmp_path) -> FastAPI:
    db_copy = tmp_path / "Pytre_test.db"
    shutil.copy(TEST_DB_PATH, db_copy)
    monkeypatch.setattr(kee_module, "KEE_FILE", db_copy)
    return create_app(master_key=TEST_DB_PASSWORD)


def set_account(app: FastAPI, auth_type: AuthType, username: str = ACCOUNT) -> None:
    """The account `username`, by default the one of the user running the tests, of type `auth_type`"""
    user = User(app.state.server.app_ctx.users, username=username, detect_user=False)
    user.auth_type = auth_type
    user.save()


def sign_in_as(app: FastAPI, port: int, account_name: str) -> dict:
    """Answer of the local sign-in to a client the system names `account_name`, without going through the channel:
    for other names than the account running the tests"""

    async def run() -> dict:
        sessions = app.state.server.resources.sessions
        await sessions.open()
        try:
            return await LocalSignIn(app, port)._sign_in(account_name)
        finally:
            await sessions.close()

    return asyncio.run(run())


def with_local_sign_in(app: FastAPI, port: int, test: Callable[[], Awaitable[None]]) -> None:
    """Runs `test` in an event loop where the server of `app` has its sessions and its local sign-in channel open"""

    async def run() -> None:
        sessions = app.state.server.resources.sessions
        await sessions.open()
        local_sign_in = LocalSignIn(app, port)
        local_sign_in.start()
        try:
            await test()
        finally:
            await local_sign_in.stop()
            await sessions.close()

    asyncio.run(run())


def test_local_account_gets_a_session(app, channel_port, caplog):
    set_account(app, AuthType.LOCAL)
    state = app.state.server

    async def test() -> None:
        session = await asyncio.to_thread(request_local_session, channel_port)

        secret = state.app_ctx.settings.jwt_secret
        payload = decode_token(session.access_token, secret, TokenType.ACCESS)
        assert payload["sub"] == ACCOUNT
        assert opened_locally(payload)
        assert opened_locally(decode_token(session.refresh_token, secret, TokenType.REFRESH))
        [opened] = await state.resources.sessions.user_active_sessions(ACCOUNT)
        assert opened.sid == payload["sid"]
        assert opened.last_address == LOCAL_ADDRESS

    with caplog.at_level(logging.INFO):
        with_local_sign_in(app, channel_port, test)

    [record] = audit_records(caplog, "client.local_login")
    assert audit_fields(record)["actor"] == ACCOUNT
    assert audit_fields(record)["ip"] == LOCAL_ADDRESS


@pytest.mark.parametrize("auth_type", [AuthType.BASIC, AuthType.OIDC], ids=lambda t: t.value)
def test_basic_or_oidc_account_running_the_tests_follows_its_name(app, channel_port, caplog, auth_type):
    """Through the real channel: a session for a domain account, refused for an account of the machine (and on
    Linux), see the tests with other names below"""
    set_account(app, auth_type)

    async def test() -> None:
        if DOMAIN_SEPARATOR in ACCOUNT:
            session = await asyncio.to_thread(request_local_session, channel_port)
            payload = decode_token(
                session.access_token, app.state.server.app_ctx.settings.jwt_secret, TokenType.ACCESS
            )
            assert payload["sub"] == ACCOUNT
        else:
            with pytest.raises(LocalSignInRefusedError):
                await asyncio.to_thread(request_local_session, channel_port)

    with caplog.at_level(logging.INFO):
        with_local_sign_in(app, channel_port, test)

    if DOMAIN_SEPARATOR not in ACCOUNT:
        [record] = audit_records(caplog, "client.local_login.failed")
        assert f": {auth_type} account without a domain, not Local" in record.getMessage()


@pytest.mark.parametrize("auth_type", [AuthType.LOCAL, AuthType.BASIC, AuthType.OIDC], ids=lambda t: t.value)
def test_any_active_account_named_after_a_domain_account_gets_a_session(app, channel_port, auth_type):
    """A Basic or OIDC account too: a domain account can only be the user's own"""
    set_account(app, auth_type, DOMAIN_ACCOUNT)

    answer = sign_in_as(app, channel_port, DOMAIN_ACCOUNT)

    secret = app.state.server.app_ctx.settings.jwt_secret
    payload = decode_token(answer["access_token"], secret, TokenType.ACCESS)
    assert payload["sub"] == DOMAIN_ACCOUNT
    assert opened_locally(payload)
    assert opened_locally(decode_token(answer["refresh_token"], secret, TokenType.REFRESH))


def test_local_account_named_after_an_account_of_the_machine_gets_a_session(app, channel_port):
    set_account(app, AuthType.LOCAL, MACHINE_ACCOUNT)

    answer = sign_in_as(app, channel_port, MACHINE_ACCOUNT)

    assert "access_token" in answer


@pytest.mark.parametrize("auth_type", [AuthType.BASIC, AuthType.OIDC], ids=lambda t: t.value)
def test_basic_or_oidc_account_named_after_an_account_of_the_machine_is_refused(app, channel_port, caplog, auth_type):
    """A plain name such as admin: anyone with an account of that name on the machine would otherwise take it"""
    set_account(app, auth_type, MACHINE_ACCOUNT)

    with caplog.at_level(logging.INFO):
        answer = sign_in_as(app, channel_port, MACHINE_ACCOUNT)

    assert answer["error"] == SignInErrorCode.REFUSED.value  # no tokens: no session either
    [record] = audit_records(caplog, "client.local_login.failed")
    assert record.getMessage().startswith(
        f"Failed local sign-in for {MACHINE_ACCOUNT!r}: {auth_type} account without a domain, not Local"
    )


@pytest.mark.parametrize(
    "auth_type, reason",
    [
        pytest.param(None, "unknown account", id="unknown"),
        pytest.param(AuthType.NONE, "disabled account", id="disabled"),
    ],
)
def test_unknown_or_disabled_account_is_refused(app, channel_port, caplog, auth_type, reason):
    """The same message whatever the reason (the name comes from the system: it can only be the user's own)"""
    if auth_type is not None:
        set_account(app, auth_type)
    sessions = app.state.server.resources.sessions

    async def test() -> None:
        with pytest.raises(LocalSignInRefusedError, match=r"No account '.+' can sign in locally on this server"):
            await asyncio.to_thread(request_local_session, channel_port)
        assert await sessions.user_active_sessions(ACCOUNT) == []

    with caplog.at_level(logging.INFO):
        with_local_sign_in(app, channel_port, test)

    [record] = audit_records(caplog, "client.local_login.failed")
    assert record.getMessage().startswith(f"Failed local sign-in for {ACCOUNT!r}: {reason}")
    assert audit_records(caplog, "client.local_login") == []


def test_answer_too_slow_is_a_server_error(app, channel_port, monkeypatch):
    """The client gets an answer before giving up, and the late sign-in is cancelled: no session left behind"""
    set_account(app, AuthType.LOCAL)
    monkeypatch.setattr(local_sign_in_module, "ANSWER_TIMEOUT_SECS", 0.2)
    original = LocalSignIn._sign_in

    async def slow_sign_in(self, account: str) -> dict:
        await asyncio.sleep(1)
        return await original(self, account)

    monkeypatch.setattr(LocalSignIn, "_sign_in", slow_sign_in)
    sessions = app.state.server.resources.sessions

    async def test() -> None:
        with pytest.raises(LocalSignInError, match="Server error") as raised:
            await asyncio.to_thread(request_local_session, channel_port)
        assert not isinstance(raised.value, LocalSignInRefusedError)
        await asyncio.sleep(1.2)  # after the slow sign-in would have ended
        assert await sessions.user_active_sessions(ACCOUNT) == []

    with_local_sign_in(app, channel_port, test)


def test_stop_ends_the_channel_thread(app, channel_port):
    async def run() -> None:
        local_sign_in = LocalSignIn(app, channel_port)
        local_sign_in.start()
        thread = local_sign_in._thread
        assert thread is not None and thread.is_alive()

        await local_sign_in.stop()

        assert not thread.is_alive()

    asyncio.run(run())
