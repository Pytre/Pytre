"""
Tests for Pytre_Server/auth_token.py
"""

import secrets
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from Pytre_Server.auth_token import JWT_ALGORITHM, LOCAL_CLAIM, TokenType, create_token, decode_token, opened_locally


def _access_token(secret: str, username: str = "alice") -> str:
    return create_token(username, secret, TokenType.ACCESS, sid="session-1")


def _refresh_token(secret: str, username: str = "alice") -> str:
    return create_token(username, secret, TokenType.REFRESH, sid="session-1", jti="refresh-1")


@pytest.mark.unit
def test_create_and_decode_token_round_trips():
    secret = secrets.token_urlsafe(32)

    token = _access_token(secret)
    claims = decode_token(token, secret, TokenType.ACCESS)

    assert claims["sub"] == "alice"
    assert claims["type"] == "ACCESS"
    assert claims["sid"] == "session-1"
    assert "iat" in claims
    assert "exp" in claims


@pytest.mark.unit
def test_create_token_sets_expiry_from_token_type():
    secret = secrets.token_urlsafe(32)

    access_claims = decode_token(_access_token(secret), secret, TokenType.ACCESS)
    refresh_claims = decode_token(_refresh_token(secret), secret, TokenType.REFRESH)

    access_lifetime = access_claims["exp"] - access_claims["iat"]
    refresh_lifetime = refresh_claims["exp"] - refresh_claims["iat"]
    assert refresh_lifetime > access_lifetime


@pytest.mark.unit
def test_decode_token_rejects_wrong_secret():
    secret = secrets.token_urlsafe(32)
    token = _access_token(secret)

    with pytest.raises(jwt.InvalidTokenError):
        decode_token(token, secrets.token_urlsafe(32), TokenType.ACCESS)


@pytest.mark.unit
def test_decode_token_rejects_expired_token():
    secret = secrets.token_urlsafe(32)
    expired_claims = {
        "sub": "alice",
        "iat": datetime.now(UTC) - timedelta(minutes=40),
        "exp": datetime.now(UTC) - timedelta(minutes=10),
        "type": TokenType.ACCESS.claim,
        "sid": "session-1",
    }
    token = jwt.encode(expired_claims, secret, algorithm=JWT_ALGORITHM)

    with pytest.raises(jwt.ExpiredSignatureError):
        decode_token(token, secret, TokenType.ACCESS)


@pytest.mark.unit
def test_decode_token_rejects_garbage_token():
    with pytest.raises(jwt.InvalidTokenError):
        decode_token("not-a-token", secrets.token_urlsafe(32), TokenType.ACCESS)


@pytest.mark.unit
def test_decode_token_rejects_refresh_token_used_as_access_token():
    """The "type" claim stops a long-lived refresh token from being usable as a short-lived
    access token (or vice versa) - a stolen refresh token alone must not grant API access."""
    secret = secrets.token_urlsafe(32)
    refresh_token = _refresh_token(secret)

    with pytest.raises(jwt.InvalidTokenError):
        decode_token(refresh_token, secret, TokenType.ACCESS)


@pytest.mark.unit
def test_decode_token_rejects_access_token_used_as_refresh_token():
    secret = secrets.token_urlsafe(32)
    access_token = _access_token(secret)

    with pytest.raises(jwt.InvalidTokenError):
        decode_token(access_token, secret, TokenType.REFRESH)


@pytest.mark.unit
def test_create_and_decode_admin_token_round_trips():
    secret = secrets.token_urlsafe(32)

    token = create_token("alice", secret, TokenType.ADMIN)
    claims = decode_token(token, secret, TokenType.ADMIN)

    assert claims["sub"] == "alice"
    assert claims["type"] == "ADMIN"


@pytest.mark.unit
def test_decode_token_rejects_admin_token_used_as_access_token():
    """The admin webui session token must not double as an API access token, or vice versa -
    the two surfaces (browser cookie session, JSON API bearer token) must stay isolated."""
    secret = secrets.token_urlsafe(32)
    admin_token = create_token("alice", secret, TokenType.ADMIN)

    with pytest.raises(jwt.InvalidTokenError):
        decode_token(admin_token, secret, TokenType.ACCESS)


@pytest.mark.unit
def test_admin_token_lifetime_is_eight_hours():
    """The absolute cap on an admin webui session - enforced natively by `exp`, independently of
    the inactivity timeout below."""
    assert TokenType.ADMIN.lifetime == timedelta(hours=8)


@pytest.mark.unit
def test_admin_session_timeout_is_one_hour():
    assert TokenType.ADMIN.session_timeout == timedelta(hours=1)


@pytest.mark.unit
def test_access_and_refresh_tokens_have_no_session_timeout():
    """ACCESS/REFRESH have no notion of inactivity - only `exp` ever governs their validity."""
    assert TokenType.ACCESS.session_timeout is None
    assert TokenType.REFRESH.session_timeout is None


# ------------------------------------------------------------------------------
# Tokens of the client API: tied to a session
# ------------------------------------------------------------------------------


@pytest.mark.unit
def test_token_types_are_distinct_members():
    """A member of an Enum with the value of another one would be its alias: TokenType.JOB would be TokenType.REFRESH,
    a job token then accepted as a refresh token"""
    assert len({token_type.claim for token_type in TokenType}) == len(TokenType) == 4


@pytest.mark.unit
@pytest.mark.parametrize(
    "token_type, claims",
    [
        (TokenType.ACCESS, {"sid": "session-1"}),
        (TokenType.REFRESH, {"sid": "session-1", "jti": "refresh-1"}),
        (TokenType.JOB, {"sid": "session-1", "job": "job-1"}),
    ],
    ids=lambda value: value.name if isinstance(value, TokenType) else "",
)
def test_a_token_of_the_client_api_carries_its_session_claims(token_type, claims):
    secret = secrets.token_urlsafe(32)

    decoded = decode_token(create_token("alice", secret, token_type, **claims), secret, token_type)

    assert {name: decoded[name] for name in claims} == claims


@pytest.mark.unit
@pytest.mark.parametrize(
    "token_type, claims, missing",
    [
        (TokenType.ACCESS, {}, "sid"),
        (TokenType.REFRESH, {"sid": "session-1"}, "jti"),
        (TokenType.JOB, {"sid": "session-1"}, "job"),
    ],
    ids=["access", "refresh", "job"],
)
def test_a_token_of_the_client_api_isnt_created_without_its_session_claims(token_type, claims, missing):
    with pytest.raises(ValueError, match=missing):
        create_token("alice", secrets.token_urlsafe(32), token_type, **claims)


@pytest.mark.unit
def test_an_admin_token_carries_no_session_claim():
    secret = secrets.token_urlsafe(32)

    decoded = decode_token(create_token("alice", secret, TokenType.ADMIN, sid="ignored"), secret, TokenType.ADMIN)

    assert "sid" not in decoded


@pytest.mark.unit
def test_a_token_without_session_is_refused():
    """A token issued before the sessions, e.g. kept by a client: refused, its client signs in again"""
    secret = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    claims = {"sub": "alice", "iat": now, "exp": now + timedelta(minutes=5), "type": TokenType.ACCESS.claim}
    token = jwt.encode(claims, secret, algorithm=JWT_ALGORITHM)

    with pytest.raises(jwt.MissingRequiredClaimError):
        decode_token(token, secret, TokenType.ACCESS)


@pytest.mark.unit
@pytest.mark.parametrize("expected_type", [TokenType.ACCESS, TokenType.REFRESH], ids=["access", "refresh"])
def test_a_job_token_is_neither_an_access_nor_a_refresh_token(expected_type):
    secret = secrets.token_urlsafe(32)
    job_token = create_token("alice", secret, TokenType.JOB, sid="session-1", job="job-1")

    with pytest.raises(jwt.InvalidTokenError):
        decode_token(job_token, secret, expected_type)


@pytest.mark.unit
def test_the_end_of_its_session_caps_the_lifetime_of_a_token():
    secret = secrets.token_urlsafe(32)
    ends = datetime.now(UTC) + timedelta(minutes=5)

    token = create_token("alice", secret, TokenType.ACCESS, sid="session-1", ends=ends)
    claims = decode_token(token, secret, TokenType.ACCESS)

    assert claims["exp"] == int(ends.timestamp())


@pytest.mark.unit
def test_a_far_end_of_its_session_doesnt_extend_a_token():
    secret = secrets.token_urlsafe(32)
    ends = datetime.now(UTC) + timedelta(days=30)

    token = create_token("alice", secret, TokenType.ACCESS, sid="session-1", ends=ends)
    claims = decode_token(token, secret, TokenType.ACCESS)

    assert claims["exp"] - claims["iat"] <= TokenType.ACCESS.lifetime.total_seconds()


# ================================================================================
# Sessions opened by the local sign-in
# ================================================================================
CLIENT_API_TOKENS = [
    (TokenType.ACCESS, {"sid": "session-1"}),
    (TokenType.REFRESH, {"sid": "session-1", "jti": "refresh-1"}),
    (TokenType.JOB, {"sid": "session-1", "job": "job-1"}),
]


@pytest.mark.unit
@pytest.mark.parametrize(
    "token_type, claims", CLIENT_API_TOKENS, ids=lambda value: value.name if isinstance(value, TokenType) else ""
)
def test_a_token_of_a_session_opened_locally_tells_it(token_type, claims):
    secret = secrets.token_urlsafe(32)

    decoded = decode_token(create_token("alice", secret, token_type, local=True, **claims), secret, token_type)

    assert decoded[LOCAL_CLAIM] is True
    assert opened_locally(decoded)


@pytest.mark.unit
@pytest.mark.parametrize(
    "token_type, claims", CLIENT_API_TOKENS, ids=lambda value: value.name if isinstance(value, TokenType) else ""
)
def test_a_token_of_another_session_carries_no_local_claim(token_type, claims):
    """Tokens issued before the claim existed read the same: sessions of a sign-in with a password or SSO"""
    secret = secrets.token_urlsafe(32)

    decoded = decode_token(create_token("alice", secret, token_type, **claims), secret, token_type)

    assert LOCAL_CLAIM not in decoded
    assert not opened_locally(decoded)


@pytest.mark.unit
@pytest.mark.parametrize("value", ["true", 1, "yes"])
def test_only_a_true_local_claim_tells_a_session_opened_locally(value):
    assert not opened_locally({LOCAL_CLAIM: value})
