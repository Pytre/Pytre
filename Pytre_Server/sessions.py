"""
Sessions of the client API: one per sign-in of a client (password, SSO, password change), followed by a SQLite
registry so that a refresh token is used once only and a stolen one is detected (RFC 9700).

Each refresh token of a session carries a random `jti`: /refresh swaps it for a new one. A previous `jti` presented
again after ROTATION_GRACE comes from a copy: the whole session is revoked, the thief's newer token with it. Access
tokens carry the session id, checked against the active sessions kept in memory: no database access per request.

The registry stores fingerprints (SHA-256) of the `jti` only, never a token. Every operation runs on a thread of its
own: writes are serialized without a lock, and a burst of refreshes (e.g. once the server restarts) waits in its
queue without taking the threads shared by asyncio.to_thread().
"""

import asyncio
import hashlib
import logging
import secrets
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from enum import Enum, StrEnum
from pathlib import Path
from typing import ClassVar

from Pytre_Core.app_folders import get_install_folder
from Pytre_Core.logs_base import BaseLogs
from Pytre_Core.utils import log as _log
from Pytre_Server.auth_token import TokenType


SESSIONS_DB: Path | str = "Pytre_Sessions.db"  # default filename for server sessions database
LATEST_VERSION: int = 1  # latest version model of the sessions database

SESSION_LIFETIME = TokenType.REFRESH.lifetime  # from the sign-in, or from the last time the IdP confirmed an account
SESSION_MAX_IDLE = timedelta(days=10)  # without any refresh: an abandoned session, e.g. an old computer
ROTATION_GRACE = timedelta(seconds=30)  # previous refresh token still accepted, e.g. the answer to /refresh got lost
RETENTION = timedelta(days=7)  # an ended session is kept that long, e.g. to tell why a client was signed out
CLEANUP_INTERVAL = timedelta(hours=1)


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


class RevokeReason(StrEnum):
    REUSED = "reused"  # a refresh token used again: copied
    PASSWORD_CHANGED = "password_changed"
    AUTH_CHANGED = "auth_changed"  # signed in a way the account no longer uses
    USER_DISABLED = "user_disabled"
    USER_DELETED = "user_deleted"
    USER_RENAMED = "user_renamed"  # its sessions would otherwise be a new account's of the same name
    ADMIN = "admin"

    @property
    def label(self) -> str:
        """The reason in words, as shown in the web administration"""
        labels: dict[RevokeReason, str] = {
            RevokeReason.REUSED: "Refresh token reused",
            RevokeReason.PASSWORD_CHANGED: "Password changed",
            RevokeReason.AUTH_CHANGED: "Authentication changed",
            RevokeReason.USER_DISABLED: "Account disabled",
            RevokeReason.USER_DELETED: "Account deleted",
            RevokeReason.USER_RENAMED: "Account renamed",
            RevokeReason.ADMIN: "Revoked by an admin",
        }
        return labels[self]


class Rotation(Enum):
    ROTATED = "rotated"  # the current refresh token, or the previous one within ROTATION_GRACE: a new one is given
    REUSED = "reused"  # a refresh token already swapped: the session is revoked
    UNKNOWN = "unknown"  # no such session for this user, e.g. removed once ended
    EXPIRED = "expired"
    REVOKED = "revoked"


@dataclass(frozen=True)
class Session:
    sid: str
    username: str
    created: datetime
    last_used: datetime
    last_address: str
    expires: datetime
    revoked_at: datetime | None = None
    revoked_reason: RevokeReason | None = None

    COLUMNS: ClassVar[str] = "SID, USERNAME, CREATED, LAST_USED, LAST_ADDRESS, EXPIRES, REVOKED_AT, REVOKED_REASON"
    COLUMNS_LENGTH: ClassVar[int] = len(COLUMNS.split(","))

    @property
    def short_id(self) -> str:
        """Enough to tell a session apart in the logs, the audit log and the web administration"""
        return self.sid[:8]

    @property
    def ends(self) -> datetime:
        """When the session ends unless it's used again: at its lifetime, or after session max idle time"""
        return min(self.expires, self.last_used + SESSION_MAX_IDLE)

    @classmethod
    def from_sql_row(cls, row: tuple) -> Session:
        """A session read with the columns of COLUMNS, in this order"""
        sid, username, created, last_used, last_address, expires, revoked_at, revoked_reason = row
        return cls(
            sid=sid,
            username=username,
            created=datetime.fromisoformat(created),
            last_used=datetime.fromisoformat(last_used),
            last_address=last_address,
            expires=datetime.fromisoformat(expires),
            revoked_at=datetime.fromisoformat(revoked_at) if revoked_at else None,
            revoked_reason=RevokeReason(revoked_reason) if revoked_reason else None,
        )


@dataclass(frozen=True)
class RotationResult:
    outcome: Rotation
    session: Session | None = None
    jti: str = ""  # of the new refresh token, when ROTATED


class SessionRegistry(BaseLogs):
    """Sessions of the client API in the SQLite database `db_path`, created by open(). Every method but
    is_session_active() runs on the registry's own thread."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        super().__init__(Path(db_path) if db_path else get_install_folder() / SESSIONS_DB)

        self.latest_version: int = LATEST_VERSION

        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sessions")
        self._actives: dict[str, datetime] = {}  # sid -> end, read by every request: only changed on the loop's thread

    @property
    def _active_sql_conditions(self) -> str:
        """Conditions to include in a where clause to get active sessions"""
        return "REVOKED_AT IS NULL AND EXPIRES > ? AND LAST_USED > ?"

    @staticmethod
    def _active_sql_params(now: datetime) -> tuple[str, str]:
        """Parameters of _active_sql_conditions at `now`"""
        return SessionRegistry._iso(now), SessionRegistry._iso(now - SESSION_MAX_IDLE)

    # ------------------------------------------------------------------------------------------
    # Database management
    # ------------------------------------------------------------------------------------------
    def create_db(self) -> bool:
        try:
            with closing(sqlite3.connect(f"{self.db_uri}?mode=rwc", uri=True)) as conn:
                conn.execute(f"PRAGMA user_version = {self.latest_version};")
                conn.execute(
                    """
                        CREATE TABLE IF NOT EXISTS SESSIONS (
                            SID             TEXT    PRIMARY KEY,
                            USERNAME        TEXT    NOT NULL COLLATE NOCASE,
                            CREATED         TEXT    NOT NULL,
                            LAST_USED       TEXT    NOT NULL,
                            LAST_ADDRESS    TEXT    NOT NULL DEFAULT '',
                            EXPIRES         TEXT    NOT NULL,
                            CURRENT_JTI     TEXT    NOT NULL,
                            PREVIOUS_JTI    TEXT,
                            ROTATED_AT      TEXT,
                            REVOKED_AT      TEXT,
                            REVOKED_REASON  TEXT
                        );
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS SESSIONS_USERNAME ON SESSIONS (USERNAME);")

                conn.commit()
                self.version = self.latest_version
        except sqlite3.OperationalError as e:
            log(f"The sessions SQLite database could not be created: {e}", logging.ERROR)
            return False

        return True

    # ------------------------------------------------------------------------------------------
    # Life of the registry
    # ------------------------------------------------------------------------------------------
    async def open(self) -> None:
        """Creates the database if needed, updates it to LATEST_VERSION, then loads the active sessions.
        Raises RuntimeError if it can't be used."""
        if not await self._run_in_executor(self.check_db):
            raise RuntimeError(f"{self.db_path.name} can't be created or updated, see the logs")

        self._actives = await self._run_in_executor(self._get_active_sessions)

    async def close(self) -> None:
        await asyncio.to_thread(self._executor.shutdown, wait=True)

    async def periodic_cleanup(self) -> None:
        """Removes the ended sessions every CLEANUP_INTERVAL_SECS, until cancelled"""
        while True:
            await asyncio.sleep(CLEANUP_INTERVAL.seconds)
            try:
                await self.cleanup()
            except sqlite3.Error as e:
                log(f"Couldn't remove the ended sessions : {e}", logging.ERROR)

    # ------------------------------------------------------------------------------------------
    # On the registry's thread
    # ------------------------------------------------------------------------------------------
    async def _run_in_executor[T](self, func: Callable[..., T], *args: object) -> T:
        return await asyncio.get_running_loop().run_in_executor(self._executor, func, *args)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(f"{self.db_uri}?mode=rw", uri=True)

    def _get_active_sessions(self) -> dict[str, datetime]:
        now = self._utc_now()

        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT {Session.COLUMNS} FROM SESSIONS WHERE {self._active_sql_conditions};",
                self._active_sql_params(now),
            ).fetchall()

        return {session.sid: session.ends for session in map(Session.from_sql_row, rows)}

    def _register_session(self, username: str, address: str) -> tuple[Session, str]:
        now = self._utc_now()
        jti = self._new_id()

        session = Session(
            sid=self._new_id(),
            username=username,
            created=now,
            last_used=now,
            last_address=address,
            expires=now + SESSION_LIFETIME,
        )

        with closing(self._connect()) as conn:
            conn.execute(
                "INSERT INTO SESSIONS (SID, USERNAME, CREATED, LAST_USED, LAST_ADDRESS, EXPIRES, CURRENT_JTI) "
                "VALUES (?, ?, ?, ?, ?, ?, ?);",
                (
                    session.sid,
                    session.username,
                    self._iso(session.created),
                    self._iso(session.last_used),
                    session.last_address,
                    self._iso(session.expires),
                    self._fingerprint(jti),
                ),
            )
            conn.commit()

        return session, jti

    def _rotate_session(self, sid: str, username: str, jti: str, address: str, extend: bool = False) -> RotationResult:
        now = self._utc_now()
        now_iso = self._iso(now)

        with closing(self._connect()) as conn:
            row = conn.execute(
                f"SELECT {Session.COLUMNS}, CURRENT_JTI, PREVIOUS_JTI, ROTATED_AT FROM SESSIONS WHERE SID = ?;",
                (sid,),
            ).fetchone()
            if row is None:
                return RotationResult(Rotation.UNKNOWN)

            session = Session.from_sql_row(row[: Session.COLUMNS_LENGTH])
            current, previous, rotated_at = row[Session.COLUMNS_LENGTH :]

            if session.username.casefold() != username.casefold():
                return RotationResult(Rotation.UNKNOWN)
            if session.revoked_at is not None:
                return RotationResult(Rotation.REVOKED, session)
            if session.ends <= now:
                return RotationResult(Rotation.EXPIRED, session)

            presented = self._fingerprint(jti)
            first_use = presented == current
            in_grace = (  # previous token shortly after its swap: answer from last /refresh most likely got lost
                presented == previous and rotated_at and now - datetime.fromisoformat(rotated_at) <= ROTATION_GRACE
            )

            # the token has already been used, current session needs to be revoked
            if not first_use and not in_grace:
                conn.execute(
                    "UPDATE SESSIONS SET REVOKED_AT = ?, REVOKED_REASON = ? WHERE SID = ?;",
                    (now_iso, RevokeReason.REUSED, sid),
                )
                conn.commit()

                msg = f"Session {session.short_id} of '{username}' revoked: refresh token was reused from {address}"
                log(msg, logging.WARNING)

                revoked = replace(session, revoked_at=now, revoked_reason=RevokeReason.REUSED)
                return RotationResult(Rotation.REUSED, revoked)

            # otherwise refresh session
            new_jti = self._new_id()
            expires = now + SESSION_LIFETIME if extend else session.expires
            if first_use:
                previous = current
                rotated_at = now_iso  # the grace starts again from this swap

            conn.execute(
                "UPDATE SESSIONS SET CURRENT_JTI = ?, PREVIOUS_JTI = ?, ROTATED_AT = ?, "
                "LAST_USED = ?, LAST_ADDRESS = ?, EXPIRES = ? "
                "WHERE SID = ?;",
                (self._fingerprint(new_jti), previous, rotated_at, now_iso, address, self._iso(expires), sid),
            )
            conn.commit()

        rotated = replace(session, last_used=now, last_address=address, expires=expires)
        return RotationResult(Rotation.ROTATED, rotated, new_jti)

    def _revoke_session(self, sid: str, reason: RevokeReason) -> bool:
        now = self._utc_now()
        now_iso = self._iso(now)

        with closing(self._connect()) as conn:
            cursor = conn.execute(
                "UPDATE SESSIONS SET REVOKED_AT = ?, REVOKED_REASON = ? "
                f"WHERE SID = ? AND {self._active_sql_conditions};",
                (now_iso, reason, sid, *self._active_sql_params(now)),
            )
            conn.commit()

            revoked = cursor.rowcount == 1

        return revoked

    def _revoke_user_sessions(self, username: str, reason: RevokeReason, keep: str) -> list[str]:
        now = self._utc_now()

        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT SID FROM SESSIONS WHERE USERNAME = ? AND SID <> ? AND {self._active_sql_conditions};",
                (username, keep, *self._active_sql_params(now)),
            ).fetchall()

            sids = [sid for (sid,) in rows]

            conn.executemany(
                "UPDATE SESSIONS SET REVOKED_AT = ?, REVOKED_REASON = ? WHERE SID = ?;",
                [(self._iso(now), reason, sid) for sid in sids],
            )
            conn.commit()

        return sids

    def _user_active_sessions(self, username: str) -> list[Session]:
        now = self._utc_now()

        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT {Session.COLUMNS} FROM SESSIONS "
                f"WHERE USERNAME = ? AND {self._active_sql_conditions} "
                "ORDER BY LAST_USED DESC;",
                (username, *self._active_sql_params(now)),
            ).fetchall()

        return [Session.from_sql_row(row) for row in rows]

    def _active_and_revoked_sessions(self) -> list[Session]:
        now = self._utc_now()

        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT {Session.COLUMNS} FROM SESSIONS "
                f"WHERE ({self._active_sql_conditions}) OR REVOKED_AT IS NOT NULL "
                "ORDER BY LAST_USED DESC;",
                self._active_sql_params(now),
            ).fetchall()

        return [Session.from_sql_row(row) for row in rows]

    def _cleanup(self) -> list[str]:
        now = self._utc_now()
        limit = self._iso(self._utc_now() - RETENTION)
        idle_limit = self._iso(now - RETENTION - SESSION_MAX_IDLE)

        ended = "(REVOKED_AT IS NOT NULL AND REVOKED_AT < ?) OR EXPIRES < ? OR LAST_USED < ?"
        params = (limit, limit, idle_limit)

        with closing(self._connect()) as conn:
            rows = conn.execute(f"SELECT SID FROM SESSIONS WHERE {ended};", params).fetchall()
            conn.execute(f"DELETE FROM SESSIONS WHERE {ended};", params)
            conn.commit()

        return [sid for (sid,) in rows]

    # ------------------------------------------------------------------------------------------
    # Methods used by the routes
    # ------------------------------------------------------------------------------------------
    def is_session_active(self, sid: str) -> bool:
        """Whether the session `sid` is active, without any database access: for every request"""
        expires = self._actives.get(sid)
        return expires is not None and expires > self._utc_now()

    async def register_session(self, username: str, address: str) -> tuple[Session, str]:
        """Starts a session for `username` signed in from `address`. Returns it with the `jti` of its first refresh
        token."""
        session, jti = await self._run_in_executor(self._register_session, username, address)
        self._actives[session.sid] = session.ends
        return (session, jti)

    async def rotate_session(
        self, sid: str, username: str, jti: str, address: str, extend: bool = False
    ) -> RotationResult:
        """Swaps the refresh token `jti` of the session `sid` of `username`, presented from `address`, for a new one.
        A refresh token already swapped revokes the session, see Rotation. With `extend`, e.g. once the IdP confirmed
        its SSO account is still active, the end of the session is also pushed back by SESSION_LIFETIME."""
        result = await self._run_in_executor(self._rotate_session, sid, username, jti, address, extend)

        if result.outcome is Rotation.ROTATED and result.session is not None:
            self._actives[sid] = result.session.ends
        elif result.outcome is Rotation.REUSED:
            self._actives.pop(sid, None)

        return result

    async def revoke_session(self, sid: str, reason: RevokeReason) -> bool:
        """Revokes the session `sid`. Returns whether it was active."""
        revoked = await self._run_in_executor(self._revoke_session, sid, reason)

        if revoked:
            self._actives.pop(sid, None)

        return revoked

    async def revoke_user_sessions(self, username: str, reason: RevokeReason, keep: str = "") -> list[str]:
        """Revokes the active sessions of `username`, but the session `keep`. Returns the ones revoked."""
        sids = await self._run_in_executor(self._revoke_user_sessions, username, reason, keep)

        for sid in sids:
            self._actives.pop(sid, None)

        return sids

    async def user_active_sessions(self, username: str) -> list[Session]:
        """Active sessions of `username`, the most recently used first"""
        return await self._run_in_executor(self._user_active_sessions, username)

    async def active_and_revoked_sessions(self) -> list[Session]:
        """Sessions of every account, active or revoked, the most recently used first: a revoked one is kept
        RETENTION, one that came to its natural end isn't included (see Session.ends)"""
        return await self._run_in_executor(self._active_and_revoked_sessions)

    async def cleanup(self) -> int:
        """Removes the sessions ended for more than RETENTION. Returns how many."""
        sids = await self._run_in_executor(self._cleanup)

        for sid in sids:
            self._actives.pop(sid, None)

        return len(sids)

    # ------------------------------------------------------------------------------------------
    # Helpers methods
    # ------------------------------------------------------------------------------------------
    @staticmethod
    def _utc_now() -> datetime:
        """Returns what time is it now without microseconds"""
        return datetime.now(timezone.utc).replace(microsecond=0)  # as stored

    @staticmethod
    def _iso(moment: datetime) -> str:
        """Returns `moment` formatted as iso. Microseconds are ignored"""
        return moment.isoformat(timespec="seconds")

    @staticmethod
    def _new_id() -> str:
        """Create a new id to be used as a sid or as a jti"""
        return secrets.token_urlsafe(16)

    @staticmethod
    def _fingerprint(jti: str) -> str:
        """What the registry keeps of a `jti`: a token can't be rebuilt from it"""
        return hashlib.sha256(jti.encode("utf-8")).hexdigest()
