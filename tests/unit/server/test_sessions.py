"""
Tests for Pytre_Server/sessions.py: the registry of the sessions of the client API, on a SQLite database of the test's
folder, its clock moved by the test.
"""

import sqlite3
from collections.abc import AsyncGenerator
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

import Pytre_Server.sessions as sessions_module
from Pytre_Server.sessions import (
    ROTATION_GRACE,
    RETENTION,
    SESSION_LIFETIME,
    SESSION_MAX_IDLE,
    SESSIONS_DB,
    RevokeReason,
    Rotation,
    SessionRegistry,
)

pytestmark = [pytest.mark.unit, pytest.mark.anyio]


@pytest.fixture
def anyio_backend():
    return "asyncio"


class _Clock:
    """The time of the registry, moved forward by the test"""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)

    def advance(self, delta: timedelta) -> None:
        self.now += delta


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(SessionRegistry, "_utc_now", staticmethod(lambda: clock.now))
    return clock


@pytest.fixture
async def registry(tmp_path, clock) -> AsyncGenerator[SessionRegistry]:
    registry = SessionRegistry(tmp_path / SESSIONS_DB)
    await registry.open()
    yield registry
    await registry.close()


async def _reopened(registry: SessionRegistry) -> SessionRegistry:
    """Another registry on the same database, as after a restart of the server"""
    await registry.close()
    reopened = SessionRegistry(registry.db_path)
    await reopened.open()
    return reopened


# ------------------------------------------------------------------------------
# Database
# ------------------------------------------------------------------------------


async def test_the_database_is_next_to_the_settings_database_by_default(monkeypatch, tmp_path):
    monkeypatch.setattr(sessions_module, "get_install_folder", lambda: tmp_path)

    assert SessionRegistry().db_path == tmp_path / SESSIONS_DB


async def test_open_creates_the_database_at_its_version(registry):
    with closing(sqlite3.connect(registry.db_path)) as conn:
        version = conn.execute("PRAGMA user_version;").fetchone()[0]

    assert version == sessions_module.LATEST_VERSION


async def test_open_refuses_a_database_it_cant_create(tmp_path):
    registry = SessionRegistry(tmp_path)  # a folder: no database can be created there

    with pytest.raises(RuntimeError, match="can't be created"):
        await registry.open()

    await registry.close()


async def test_the_registry_keeps_fingerprints_of_the_refresh_tokens_only(registry):
    _session, jti = await registry.register_session("alice", "10.0.0.1")

    with closing(sqlite3.connect(registry.db_path)) as conn:
        stored = " ".join(str(value) for row in conn.execute("SELECT * FROM SESSIONS;") for value in row)

    assert jti not in stored


# ------------------------------------------------------------------------------
# Sessions
# ------------------------------------------------------------------------------


async def test_a_new_session_is_active(registry, clock):
    session, jti = await registry.register_session("alice", "10.0.0.1")

    assert registry.is_session_active(session.sid)
    assert session.created == clock.now
    assert session.expires == clock.now + SESSION_LIFETIME
    assert session.ends == clock.now + SESSION_MAX_IDLE
    assert jti


async def test_an_unknown_session_is_not_active(registry):
    assert not registry.is_session_active("unknown")


async def test_the_sessions_of_a_user_are_listed_the_most_recently_used_first(registry, clock):
    first, first_jti = await registry.register_session("alice", "10.0.0.1")
    second, _ = await registry.register_session("ALICE", "10.0.0.2")
    await registry.register_session("bob", "10.0.0.3")
    clock.advance(timedelta(hours=1))
    await registry.rotate_session(first.sid, "alice", first_jti, "10.0.0.9")

    sessions = await registry.user_active_sessions("Alice")

    assert [session.sid for session in sessions] == [first.sid, second.sid]
    assert sessions[0].last_address == "10.0.0.9"


# ------------------------------------------------------------------------------
# Rotation
# ------------------------------------------------------------------------------


async def test_the_current_refresh_token_is_swapped_for_a_new_one(registry, clock):
    session, jti = await registry.register_session("alice", "10.0.0.1")
    clock.advance(timedelta(minutes=30))

    result = await registry.rotate_session(session.sid, "alice", jti, "10.0.0.2")

    assert result.outcome is Rotation.ROTATED
    assert result.jti and result.jti != jti
    assert result.session is not None
    assert result.session.last_used == clock.now
    assert result.session.last_address == "10.0.0.2"
    assert (await registry.rotate_session(session.sid, "alice", result.jti, "10.0.0.2")).outcome is Rotation.ROTATED


async def test_the_previous_refresh_token_is_swapped_again_within_the_grace(registry, clock):
    """The answer to a /refresh got lost: the client asks again with the token it had"""
    session, jti = await registry.register_session("alice", "10.0.0.1")
    await registry.rotate_session(session.sid, "alice", jti, "10.0.0.1")
    clock.advance(ROTATION_GRACE)

    result = await registry.rotate_session(session.sid, "alice", jti, "10.0.0.1")

    assert result.outcome is Rotation.ROTATED
    assert registry.is_session_active(session.sid)


async def test_the_grace_isnt_extended_by_a_second_swap_of_the_previous_token(registry, clock):
    session, jti = await registry.register_session("alice", "10.0.0.1")
    await registry.rotate_session(session.sid, "alice", jti, "10.0.0.1")
    clock.advance(ROTATION_GRACE / 2)
    await registry.rotate_session(session.sid, "alice", jti, "10.0.0.1")  # within the grace
    clock.advance(ROTATION_GRACE)

    result = await registry.rotate_session(session.sid, "alice", jti, "10.0.0.1")

    assert result.outcome is Rotation.REUSED


@pytest.mark.parametrize("token", ["previous", "older"])
async def test_a_refresh_token_used_again_revokes_the_session(registry, clock, token):
    """A copy: the thief's newer token is cut off with the user's"""
    session, first = await registry.register_session("alice", "10.0.0.1")
    second = (await registry.rotate_session(session.sid, "alice", first, "10.0.0.1")).jti
    current = (await registry.rotate_session(session.sid, "alice", second, "10.0.0.1")).jti
    clock.advance(ROTATION_GRACE + timedelta(seconds=1))

    reused = second if token == "previous" else first
    result = await registry.rotate_session(session.sid, "alice", reused, "6.6.6.6")

    assert result.outcome is Rotation.REUSED
    assert result.session is not None and result.session.revoked_reason is RevokeReason.REUSED
    assert not registry.is_session_active(session.sid)
    assert (await registry.rotate_session(session.sid, "alice", current, "10.0.0.1")).outcome is Rotation.REVOKED


async def test_a_session_of_another_user_is_unknown(registry):
    session, jti = await registry.register_session("alice", "10.0.0.1")

    result = await registry.rotate_session(session.sid, "bob", jti, "10.0.0.1")

    assert result.outcome is Rotation.UNKNOWN
    assert registry.is_session_active(session.sid)


async def test_an_unknown_session_isnt_rotated(registry):
    assert (await registry.rotate_session("unknown", "alice", "jti", "10.0.0.1")).outcome is Rotation.UNKNOWN


# ------------------------------------------------------------------------------
# End of a session: idle, lifetime, extension
# ------------------------------------------------------------------------------


async def test_a_session_ends_once_idle_too_long(registry, clock):
    session, jti = await registry.register_session("alice", "10.0.0.1")
    clock.advance(SESSION_MAX_IDLE)

    assert not registry.is_session_active(session.sid)
    assert (await registry.rotate_session(session.sid, "alice", jti, "10.0.0.1")).outcome is Rotation.EXPIRED


async def test_each_refresh_pushes_the_idle_end_back_but_not_the_lifetime(registry, clock):
    session, jti = await registry.register_session("alice", "10.0.0.1")
    outcomes = []
    for _ in range(6):  # a refresh every 6 days: never idle 7 days, 36 days in all
        clock.advance(timedelta(days=6))
        result = await registry.rotate_session(session.sid, "alice", jti, "10.0.0.1")
        outcomes.append(result.outcome)
        jti = result.jti or jti

    assert outcomes == [Rotation.ROTATED] * 4 + [Rotation.EXPIRED] * 2  # its lifetime reached on the 30th day


async def test_an_extended_session_lasts_while_its_idp_confirms_it(registry, clock):
    """An SSO account: the session follows the policy of its IdP, pushed back by each confirmation"""
    session, jti = await registry.register_session("alice", "10.0.0.1")
    for _ in range(10):  # 60 days
        clock.advance(timedelta(days=6))
        result = await registry.rotate_session(session.sid, "alice", jti, "10.0.0.1", extend=True)
        assert result.outcome is Rotation.ROTATED
        jti = result.jti

    assert result.session is not None and result.session.expires == clock.now + SESSION_LIFETIME
    assert registry.is_session_active(session.sid)


async def test_the_end_kept_in_memory_follows_the_rotations(registry, clock):
    session, jti = await registry.register_session("alice", "10.0.0.1")
    clock.advance(timedelta(days=6))
    await registry.rotate_session(session.sid, "alice", jti, "10.0.0.1")
    clock.advance(timedelta(days=6))  # 12 days after the sign-in, 6 after the last use

    assert registry.is_session_active(session.sid)


# ------------------------------------------------------------------------------
# Revocation
# ------------------------------------------------------------------------------


async def test_a_revoked_session_is_no_longer_active(registry):
    session, jti = await registry.register_session("alice", "10.0.0.1")

    assert await registry.revoke_session(session.sid, RevokeReason.ADMIN) is True

    assert not registry.is_session_active(session.sid)
    assert await registry.revoke_session(session.sid, RevokeReason.ADMIN) is False
    assert (await registry.rotate_session(session.sid, "alice", jti, "10.0.0.1")).outcome is Rotation.REVOKED
    assert await registry.user_active_sessions("alice") == []


async def test_active_and_revoked_sessions_of_every_account_the_most_recently_used_first(registry, clock):
    """What the web administration lists: a session that came to its natural end isn't, a revoked one is"""
    idle, _ = await registry.register_session("carol", "10.0.0.3")
    clock.advance(SESSION_MAX_IDLE + timedelta(hours=1))  # carol's session ended without being used
    revoked, _ = await registry.register_session("bob", "10.0.0.2")
    clock.advance(timedelta(minutes=1))
    active, _ = await registry.register_session("alice", "10.0.0.1")
    await registry.revoke_session(revoked.sid, RevokeReason.REUSED)

    sessions = await registry.active_and_revoked_sessions()

    assert [session.sid for session in sessions] == [active.sid, revoked.sid]
    assert sessions[0].revoked_at is None
    assert sessions[1].revoked_at == clock.now and sessions[1].revoked_reason is RevokeReason.REUSED
    assert idle.sid not in {session.sid for session in sessions}


@pytest.mark.parametrize("reason", list(RevokeReason))
def test_each_revoke_reason_has_a_label(reason):
    """Shown in the list of the client sessions of the web administration"""
    assert reason.label


async def test_the_sessions_of_a_user_are_revoked_but_the_one_kept(registry):
    kept, _ = await registry.register_session("alice", "10.0.0.1")
    other, _ = await registry.register_session("Alice", "10.0.0.2")
    bob, _ = await registry.register_session("bob", "10.0.0.3")

    revoked = await registry.revoke_user_sessions("ALICE", RevokeReason.PASSWORD_CHANGED, keep=kept.sid)

    assert revoked == [other.sid]
    assert registry.is_session_active(kept.sid)
    assert not registry.is_session_active(other.sid)
    assert registry.is_session_active(bob.sid)


# ------------------------------------------------------------------------------
# Restart and cleanup
# ------------------------------------------------------------------------------


async def test_the_active_sessions_are_known_again_after_a_restart(registry):
    active, jti = await registry.register_session("alice", "10.0.0.1")
    revoked, _ = await registry.register_session("bob", "10.0.0.2")
    await registry.revoke_session(revoked.sid, RevokeReason.ADMIN)

    reopened = await _reopened(registry)
    try:
        assert reopened.is_session_active(active.sid)
        assert not reopened.is_session_active(revoked.sid)
        assert (await reopened.rotate_session(active.sid, "alice", jti, "10.0.0.1")).outcome is Rotation.ROTATED
    finally:
        await reopened.close()


def _stored_sids(registry: SessionRegistry) -> set[str]:
    with closing(sqlite3.connect(registry.db_path)) as conn:
        return {sid for (sid,) in conn.execute("SELECT SID FROM SESSIONS;")}


async def test_cleanup_removes_the_sessions_ended_for_longer_than_the_retention(registry, clock):
    idle, _ = await registry.register_session("bob", "10.0.0.2")
    clock.advance(SESSION_MAX_IDLE + RETENTION / 2)  # idle: ended RETENTION / 2 ago
    revoked, _ = await registry.register_session("alice", "10.0.0.1")
    await registry.revoke_session(revoked.sid, RevokeReason.ADMIN)
    active, _ = await registry.register_session("carol", "10.0.0.3")

    assert await registry.cleanup() == 0  # none ended RETENTION ago yet

    clock.advance(RETENTION / 2 + timedelta(seconds=1))
    assert await registry.cleanup() == 1
    assert _stored_sids(registry) == {revoked.sid, active.sid}

    clock.advance(RETENTION / 2)
    assert await registry.cleanup() == 1
    assert _stored_sids(registry) == {active.sid}
    assert registry.is_session_active(active.sid)
    assert idle.sid not in registry._actives
