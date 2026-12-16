from datetime import UTC, datetime, timedelta
from enum import Enum

import jwt

from Pytre_Core.remote_protocol import JOB_MAX_DURATION

JWT_ALGORITHM = "HS256"
LOCAL_CLAIM: str = "local"  # true in the tokens of a session opened by the local sign-in


class TokenType(Enum):
    """Kinds of tokens: the value written in their `type` claim, their lifetime at most, and the claims tying them to
    a client session, see Pytre_Server/sessions.py - none for the web administration, which has its own session"""

    ACCESS = ("ACCESS", timedelta(minutes=30), ("sid",))
    JOB = ("JOB", JOB_MAX_DURATION, ("sid", "job"))  # job: the one it gives access to
    REFRESH = ("REFRESH", timedelta(days=30), ("sid", "jti"))  # jti: the id swapped at each refresh
    ADMIN = ("ADMIN", timedelta(hours=8), ())

    def __init__(self, claim: str, lifetime: timedelta, session_claims: tuple[str, ...]) -> None:
        self.claim = claim
        self.lifetime = lifetime
        self.session_claims = session_claims

    @property
    def session_timeout(self) -> timedelta | None:
        """Inactivity timeout that should be applied to revoke token before its expiration.
        It's up to the caller to enforce it."""
        return {
            TokenType.ADMIN: timedelta(hours=1),
        }.get(self)


def create_token(
    username: str,
    key: str,
    type: TokenType,
    sid: str = "",
    jti: str = "",
    job: str = "",
    ends: datetime | None = None,
    local: bool = False,
) -> str:
    """A token of `type` for `username`, signed with `key`. A token of the client API carries its session `sid`, a
    refresh token its `jti` too, a job token the `job` it gives access to. `ends` caps its lifetime.
    With `local`, it tells its session was opened by the local sign-in, see opened_locally().
    Raises ValueError if a session claim is missing."""

    claims = {"sid": sid, "jti": jti, "job": job}

    missing = [name for name in type.session_claims if not claims[name]]
    if missing:
        raise ValueError(f"A {type.name} token needs its {', '.join(missing)}")

    now = datetime.now(UTC)
    expires = now + type.lifetime if ends is None else min(now + type.lifetime, ends)

    payload: dict[str, str | bool | datetime]
    payload = {"sub": username, "iat": now, "exp": expires, "type": type.claim}
    payload |= {name: claims[name] for name in type.session_claims}
    if local:
        payload[LOCAL_CLAIM] = True

    return jwt.encode(payload, key, algorithm=JWT_ALGORITHM)


def decode_token(token: str, key: str, expected_type: TokenType) -> dict:
    """Raises jwt.InvalidTokenError if invalid/expired, if it is not an `expected_type` token, or if it lacks a claim
    of its type, e.g. a token of the client API issued without a session."""

    required = ["exp", "iat", "sub", *expected_type.session_claims]

    # decode with require option: on missing claim raises MissingRequiredClaimError (a subclass of InvalidTokenError)
    payload = jwt.decode(token, key, algorithms=[JWT_ALGORITHM], options={"require": required})

    token_type = payload.get("type")
    if token_type != expected_type.claim:
        raise jwt.InvalidTokenError(f"Expected a {expected_type.claim} token, got {token_type}")

    return payload


def opened_locally(payload: dict) -> bool:
    """Whether the decoded token tells its session was opened by the local sign-in: the operating system proved who
    the user is, without any password or identity provider"""
    return payload.get(LOCAL_CLAIM) is True


if __name__ == "__main__":
    from Pytre_Core.context import AppContext, AppMode
    from Pytre_Server.master_key import get_master_key_interactive

    master_key: str | None = get_master_key_interactive()

    if master_key:
        app_ctx = AppContext(master_key=master_key, mode=AppMode.SERVER)
        token = create_token("dummy_user", app_ctx.settings.jwt_secret, TokenType.ACCESS, sid="dummy")
        decoded = jwt.decode(token, options={"verify_signature": False})
        print(decoded)
