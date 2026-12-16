"""
Integration test for the POST /refresh route.
Uses the shared `client` fixture (dedicated test KeePass database) - runs by default, no
personal setup or docker container needed.
"""

import logging
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import httpx2
import jwt
import pytest
from authlib.oauth2.rfc6749.errors import OAuth2Error

import Pytre_Server.sessions as sessions_module
from Pytre_Core.users import AuthType, OidcLink, User, hash_password
from Pytre_Server.auth_token import JWT_ALGORITHM, TokenType, decode_token, opened_locally
from Pytre_Server.sessions import Session, SessionRegistry
from tests.integration.conftest import TEST_USER_PASSWORD, TEST_USERNAME
from tests.integration.routes.conftest import (
    SSO_ISSUER,
    SSO_USERNAME,
    active_session,
    client_from,
    make_oidc_provider,
    make_oidc_user,
    start_session,
)

pytestmark = pytest.mark.integration


def _login(client) -> dict[str, str]:
    response = client.post("/login", json={"username": TEST_USERNAME, "password": TEST_USER_PASSWORD})
    return response.json()


def test_refresh_swaps_the_refresh_token_for_a_new_one_and_an_access_token(client):
    refresh_token = _login(client)["refresh_token"]

    response = client.post("/refresh", json={"refresh_token": refresh_token})

    assert response.status_code == 200
    assert response.json()["access_token"]
    new_refresh_token = response.json()["refresh_token"]
    assert new_refresh_token != refresh_token
    assert client.post("/refresh", json={"refresh_token": new_refresh_token}).status_code == 200


def test_refresh_makes_its_address_known_to_the_account(client):
    """A client that stays signed in only uses /refresh: its address must stay known to its account, so a lockout
    of the account from every address doesn't reach it."""
    refresh_token = _login(client)["refresh_token"]

    response = client_from(client, "10.0.0.9").post("/refresh", json={"refresh_token": refresh_token})

    assert response.status_code == 200
    known_addresses = client.app.state.server.resources.login_throttle.known_addresses
    assert known_addresses.is_known(TEST_USERNAME.lower(), "10.0.0.9") is True


def test_refresh_with_an_invalid_token_does_not_make_its_address_known(client):
    client_from(client, "10.0.0.9").post("/refresh", json={"refresh_token": "not-a-real-token"})

    assert client.app.state.server.resources.login_throttle.known_addresses.addresses == {}


def test_refresh_rejects_invalid_token(client):
    response = client.post("/refresh", json={"refresh_token": "not-a-real-token"})

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid or expired refresh token"


def test_refresh_rejects_an_access_token_used_as_a_refresh_token(client):
    """The "type" claim on the JWT stops an access token from being usable where a refresh
    token is expected - the two must not be interchangeable."""
    access_token = _login(client)["access_token"]

    response = client.post("/refresh", json={"refresh_token": access_token})

    assert response.status_code == 401


def test_refresh_rejects_token_for_a_nonexistent_user(client):
    """New protection from centralizing the user.exists check into username_from_token():
    /refresh never verified the account still existed before this - a well-formed, correctly
    signed refresh token for a deleted (or forged) user used to mint a fresh access token."""
    _session, forged_token, _access_token = start_session(client, "no-such-user")

    response = client.post("/refresh", json={"refresh_token": forged_token})

    assert response.status_code == 401


def test_old_refresh_token_is_rejected_once_the_user_is_disabled(isolated_client, caplog):
    """Regression: username_from_token() used to check only user.exists - a user switched to
    AuthType.NONE kept using an already-issued refresh token until it expired on its own (up to
    30 days)."""
    refresh_token = _login(isolated_client)["refresh_token"]

    # Mutate through the same AppContext the running server already has open in memory - a
    # separate AppContext(master_key=...) would write to the same file but stay invisible to the
    # server's own already-open KeePass copy until an explicit reload.
    app_ctx = isolated_client.app.state.server.app_ctx
    user = User(app_ctx.users, username=TEST_USERNAME)
    user.auth_type = AuthType.NONE
    user.save()

    with caplog.at_level(logging.INFO):
        response = isolated_client.post("/refresh", json={"refresh_token": refresh_token})

    assert response.status_code == 401
    assert any("disabled user" in r.message for r in caplog.records)


def test_refresh_log_names_unknown_user_not_a_generic_message(client, caplog):
    """The client-facing error stays generic (anti-enumeration), but the server log names the
    actual reason - here, that the token's username doesn't correspond to anyone."""
    _session, forged_token, _access_token = start_session(client, "no-such-user")

    with caplog.at_level(logging.INFO):
        client.post("/refresh", json={"refresh_token": forged_token})

    assert any("unknown user" in r.message for r in caplog.records)


def test_old_refresh_token_is_rejected_after_password_change(isolated_client):
    """Changed without going through the web administration, which also revokes the sessions: the tokens issued
    before are refused by their date alone"""
    refresh_token = _login(isolated_client)["refresh_token"]
    # password_changed_at and the JWT "iat" claim are both second-precision - without this,
    # a login and a password change landing in the same wall-clock second are indistinguishable
    # in order, so the revocation check below could pass by pure timing luck.
    time.sleep(1)
    user = User(isolated_client.app.state.server.app_ctx.users, username=TEST_USERNAME)
    user.password_hash = hash_password("a-new-password")
    user.save()

    response = isolated_client.post("/refresh", json={"refresh_token": refresh_token})

    assert response.status_code == 401


# ================================================================================
# /refresh - OIDC active account verification (Lot 6, see Pytre_Server.oidc.verify_still_active)
# ================================================================================


def _oidc_session(client, username: str = SSO_USERNAME) -> tuple[Session, str]:
    """A session of `username` started a day ago, so that a pushed back end shows. Returns it with its refresh
    token."""
    real_now = SessionRegistry._utc_now
    with patch.object(SessionRegistry, "_utc_now", staticmethod(lambda: real_now() - timedelta(days=1))):
        session, refresh_token, _access_token = start_session(client, username)
    return session, refresh_token


def _oidc_refresh_token(client) -> str:
    return _oidc_session(client)[1]


def _expires(client, username: str = SSO_USERNAME) -> datetime:
    """End of the active session of `username`, before its idle limit"""
    session = active_session(client, username)
    assert session is not None
    return session.expires


def test_refresh_skips_idp_check_when_last_verified_is_recent(isolated_client, fake_refresh_grant):
    app_ctx = isolated_client.app.state.server.app_ctx
    make_oidc_user(
        app_ctx,
        oidc_link=OidcLink(
            issuer=SSO_ISSUER,
            sub="sub-123",
            refresh_token="idp-refresh-token",
            last_verified=datetime.now(UTC) - timedelta(minutes=5),
        ),
    )

    session, refresh_token = _oidc_session(isolated_client)

    response = isolated_client.post("/refresh", json={"refresh_token": refresh_token})

    assert response.status_code == 200
    assert fake_refresh_grant.calls == 0
    assert _expires(isolated_client) == session.expires  # not reverified this call: the session isn't pushed back


def test_refresh_triggers_idp_check_when_last_verified_is_overdue(
    isolated_client, install_idp_transport, fake_refresh_grant
):
    app_ctx = isolated_client.app.state.server.app_ctx
    make_oidc_provider(app_ctx)
    make_oidc_user(
        app_ctx,
        oidc_link=OidcLink(
            issuer=SSO_ISSUER,
            sub="sub-123",
            refresh_token="idp-refresh-token",
            last_verified=datetime.now(UTC) - timedelta(hours=2),
        ),
    )

    session, refresh_token = _oidc_session(isolated_client)

    response = isolated_client.post("/refresh", json={"refresh_token": refresh_token})

    assert response.status_code == 200
    assert fake_refresh_grant.calls == 1
    assert _expires(isolated_client) > session.expires  # reverified this call: the session is pushed back


def test_refresh_triggers_idp_check_when_never_verified(isolated_client, install_idp_transport, fake_refresh_grant):
    app_ctx = isolated_client.app.state.server.app_ctx
    make_oidc_provider(app_ctx)
    make_oidc_user(
        app_ctx,
        oidc_link=OidcLink(issuer=SSO_ISSUER, sub="sub-123", refresh_token="idp-refresh-token", last_verified=None),
    )

    response = isolated_client.post("/refresh", json={"refresh_token": _oidc_refresh_token(isolated_client)})

    assert response.status_code == 200
    assert fake_refresh_grant.calls == 1


def test_successful_reverification_rotates_refresh_token_and_bumps_last_verified(
    isolated_client, install_idp_transport, fake_refresh_grant
):
    app_ctx = isolated_client.app.state.server.app_ctx
    make_oidc_provider(app_ctx)
    original_last_verified = datetime.now(UTC) - timedelta(hours=2)
    make_oidc_user(
        app_ctx,
        oidc_link=OidcLink(
            issuer=SSO_ISSUER, sub="sub-123", refresh_token="old-refresh-token", last_verified=original_last_verified
        ),
    )
    fake_refresh_grant.response = {"access_token": "idp-access", "refresh_token": "rotated-refresh-token"}

    response = isolated_client.post("/refresh", json={"refresh_token": _oidc_refresh_token(isolated_client)})

    assert response.status_code == 200
    reloaded = User(app_ctx.users, username=SSO_USERNAME)
    assert reloaded.oidc_link is not None
    assert reloaded.oidc_link.refresh_token == "rotated-refresh-token"
    assert reloaded.oidc_link.last_verified is not None
    assert reloaded.oidc_link.last_verified > original_last_verified


# ================================================================================
# /refresh - the session of a reverified OIDC account pushed back
# ================================================================================


def test_successful_reverification_pushes_the_session_back(isolated_client, install_idp_transport, fake_refresh_grant):
    app_ctx = isolated_client.app.state.server.app_ctx
    make_oidc_provider(app_ctx)
    make_oidc_user(
        app_ctx,
        oidc_link=OidcLink(
            issuer=SSO_ISSUER,
            sub="sub-123",
            refresh_token="old-refresh-token",
            last_verified=datetime.now(UTC) - timedelta(hours=2),
        ),
    )
    session, refresh_token = _oidc_session(isolated_client)

    response = isolated_client.post("/refresh", json={"refresh_token": refresh_token})

    assert response.status_code == 200
    pushed_back = _expires(isolated_client) - session.expires  # SESSION_LIFETIME from now, a day after the sign-in
    assert timedelta(days=1) <= pushed_back <= timedelta(days=1, minutes=1)  # the clock moved on meanwhile


def test_idp_invalid_grant_rejects_refresh_and_leaves_link_untouched(
    isolated_client, install_idp_transport, fake_refresh_grant
):
    app_ctx = isolated_client.app.state.server.app_ctx
    make_oidc_provider(app_ctx)
    original_last_verified = datetime.now(UTC) - timedelta(hours=2)
    make_oidc_user(
        app_ctx,
        oidc_link=OidcLink(
            issuer=SSO_ISSUER, sub="sub-123", refresh_token="old-refresh-token", last_verified=original_last_verified
        ),
    )
    fake_refresh_grant.exc = OAuth2Error(error="invalid_grant")

    response = isolated_client.post("/refresh", json={"refresh_token": _oidc_refresh_token(isolated_client)})

    assert response.status_code == 401
    reloaded = User(app_ctx.users, username=SSO_USERNAME)
    assert reloaded.oidc_link is not None
    assert reloaded.oidc_link.refresh_token == "old-refresh-token"
    assert reloaded.oidc_link.last_verified == original_last_verified


def test_network_error_within_grace_window_is_tolerated(isolated_client, install_idp_transport, fake_refresh_grant):
    app_ctx = isolated_client.app.state.server.app_ctx
    make_oidc_provider(app_ctx)
    original_last_verified = datetime.now(UTC) - timedelta(hours=2)
    make_oidc_user(
        app_ctx,
        oidc_link=OidcLink(
            issuer=SSO_ISSUER, sub="sub-123", refresh_token="old-refresh-token", last_verified=original_last_verified
        ),
    )
    fake_refresh_grant.exc = httpx2.ConnectTimeout("boom")

    session, refresh_token = _oidc_session(isolated_client)

    response = isolated_client.post("/refresh", json={"refresh_token": refresh_token})

    assert response.status_code == 200
    assert _expires(isolated_client) == session.expires  # tolerated, not reverified: the session isn't pushed back
    reloaded = User(app_ctx.users, username=SSO_USERNAME)
    assert reloaded.oidc_link is not None
    # key anti-regression assertion: a tolerated failure must never extend trust
    assert reloaded.oidc_link.last_verified == original_last_verified


def test_network_error_beyond_grace_window_rejects(isolated_client, install_idp_transport, fake_refresh_grant):
    app_ctx = isolated_client.app.state.server.app_ctx
    make_oidc_provider(app_ctx)
    make_oidc_user(
        app_ctx,
        oidc_link=OidcLink(
            issuer=SSO_ISSUER,
            sub="sub-123",
            refresh_token="old-refresh-token",
            last_verified=datetime.now(UTC) - timedelta(hours=25),
        ),
    )
    fake_refresh_grant.exc = httpx2.ConnectTimeout("boom")

    response = isolated_client.post("/refresh", json={"refresh_token": _oidc_refresh_token(isolated_client)})

    assert response.status_code == 401


def test_missing_provider_rejects_refresh_immediately(isolated_client, fake_refresh_grant):
    app_ctx = isolated_client.app.state.server.app_ctx
    # no provider configured for this issuer at all
    make_oidc_user(
        app_ctx,
        oidc_link=OidcLink(
            issuer=SSO_ISSUER,
            sub="sub-123",
            refresh_token="idp-refresh-token",
            last_verified=datetime.now(UTC) - timedelta(hours=2),
        ),
    )

    response = isolated_client.post("/refresh", json={"refresh_token": _oidc_refresh_token(isolated_client)})

    assert response.status_code == 401
    assert fake_refresh_grant.calls == 0


def test_disabled_provider_rejects_refresh_immediately(isolated_client, fake_refresh_grant):
    """Provisional per Pytre_Server.oidc.verify_still_active() - a provider disabled/removed by an
    admin is treated as a deliberate revocation, not a transient failure to tolerate."""
    app_ctx = isolated_client.app.state.server.app_ctx
    make_oidc_provider(app_ctx, enabled=False)
    make_oidc_user(
        app_ctx,
        oidc_link=OidcLink(
            issuer=SSO_ISSUER,
            sub="sub-123",
            refresh_token="idp-refresh-token",
            last_verified=datetime.now(UTC) - timedelta(hours=2),
        ),
    )

    response = isolated_client.post("/refresh", json={"refresh_token": _oidc_refresh_token(isolated_client)})

    assert response.status_code == 401
    assert fake_refresh_grant.calls == 0


def test_refresh_rejects_immediately_when_refresh_token_is_missing(isolated_client, fake_refresh_grant):
    app_ctx = isolated_client.app.state.server.app_ctx
    make_oidc_user(app_ctx, oidc_link=OidcLink(issuer=SSO_ISSUER, sub="sub-123", refresh_token="", last_verified=None))

    response = isolated_client.post("/refresh", json={"refresh_token": _oidc_refresh_token(isolated_client)})

    assert response.status_code == 401
    assert fake_refresh_grant.calls == 0


def test_refresh_rejects_immediately_when_oidc_user_has_no_oidc_link_at_all(isolated_client, fake_refresh_grant):
    app_ctx = isolated_client.app.state.server.app_ctx
    make_oidc_user(app_ctx)  # oidc_link stays None by default

    response = isolated_client.post("/refresh", json={"refresh_token": _oidc_refresh_token(isolated_client)})

    assert response.status_code == 401
    assert fake_refresh_grant.calls == 0


def test_local_session_of_an_oidc_account_without_link_is_renewed(isolated_client, fake_refresh_grant):
    """Opened by the local sign-in: the system proved who the user is, the IdP isn't asked. Without that, the client
    would open a new session through the channel at each renewal."""
    app_ctx = isolated_client.app.state.server.app_ctx
    make_oidc_user(app_ctx)  # never signed in through SSO: no link
    local = client_from(isolated_client, "127.0.0.1")
    _session, refresh_token, _access_token = start_session(local, SSO_USERNAME, local=True)

    response = local.post("/refresh", json={"refresh_token": refresh_token})

    assert response.status_code == 200
    assert fake_refresh_grant.calls == 0
    secret = app_ctx.settings.jwt_secret
    renewed = decode_token(response.json()["refresh_token"], secret, TokenType.REFRESH)
    assert opened_locally(renewed)
    assert opened_locally(decode_token(response.json()["access_token"], secret, TokenType.ACCESS))


def test_local_session_of_a_linked_oidc_account_isnt_reverified(
    isolated_client, install_idp_transport, fake_refresh_grant
):
    """Even when a reverification is due: the session isn't pushed back either"""
    app_ctx = isolated_client.app.state.server.app_ctx
    make_oidc_provider(app_ctx)
    overdue = datetime.now(UTC) - timedelta(hours=2)
    make_oidc_user(
        app_ctx,
        oidc_link=OidcLink(issuer=SSO_ISSUER, sub="sub-123", refresh_token="idp-refresh-token", last_verified=overdue),
    )
    local = client_from(isolated_client, "127.0.0.1")
    session, refresh_token, _access_token = start_session(local, SSO_USERNAME, local=True)

    response = local.post("/refresh", json={"refresh_token": refresh_token})

    assert response.status_code == 200
    assert fake_refresh_grant.calls == 0
    assert _expires(isolated_client) == session.expires


def test_basic_user_refresh_is_unaffected_by_oidc_reverification(client, fake_refresh_grant):
    refresh_token = _login(client)["refresh_token"]

    session = active_session(client, TEST_USERNAME)

    response = client.post("/refresh", json={"refresh_token": refresh_token})

    assert response.status_code == 200
    assert fake_refresh_grant.calls == 0
    assert session is not None and _expires(client, TEST_USERNAME) == session.expires  # never pushed back


# ================================================================================
# /refresh - a refresh token used once only
# ================================================================================


@pytest.fixture
def no_rotation_grace(monkeypatch):
    """A refresh token already swapped is never accepted again, even at once"""
    monkeypatch.setattr(sessions_module, "ROTATION_GRACE", timedelta(seconds=-1))


@pytest.mark.usefixtures("no_rotation_grace")
def test_a_refresh_token_used_again_revokes_its_session(client):
    """A copy of a refresh token: whichever of the thief and the user comes second, the whole session ends"""
    stolen = _login(client)["refresh_token"]
    swapped = client.post("/refresh", json={"refresh_token": stolen}).json()

    response = client.post("/refresh", json={"refresh_token": stolen})

    assert response.status_code == 401
    assert client.post("/refresh", json={"refresh_token": swapped["refresh_token"]}).status_code == 401
    headers = {"Authorization": f"Bearer {swapped['access_token']}"}
    assert client.get("/servers", headers=headers).status_code == 401
    assert active_session(client, TEST_USERNAME) is None


def test_a_refresh_token_used_again_at_once_is_swapped_again(client):
    """The answer to a /refresh got lost: the client asks again with the same token, within the grace"""
    refresh_token = _login(client)["refresh_token"]
    client.post("/refresh", json={"refresh_token": refresh_token})

    response = client.post("/refresh", json={"refresh_token": refresh_token})

    assert response.status_code == 200
    assert active_session(client, TEST_USERNAME) is not None


def test_a_refresh_token_without_session_is_refused(client):
    """A token issued before the sessions: its client signs in again"""
    secret = client.app.state.server.app_ctx.settings.jwt_secret
    now = datetime.now(UTC)
    claims = {"sub": TEST_USERNAME, "iat": now, "exp": now + timedelta(days=1), "type": TokenType.REFRESH.claim}

    response = client.post("/refresh", json={"refresh_token": jwt.encode(claims, secret, algorithm=JWT_ALGORITHM)})

    assert response.status_code == 401


def test_each_sign_in_starts_its_own_session(client):
    """One per computer of the user: refreshing one doesn't touch the other"""
    first = _login(client)["refresh_token"]
    second = _login(client)["refresh_token"]

    assert client.post("/refresh", json={"refresh_token": first}).status_code == 200
    assert client.post("/refresh", json={"refresh_token": second}).status_code == 200
