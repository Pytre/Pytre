"""
Tests for Pytre_Core/remotes.py: refresh token shared by the instances of the client, under the lock of the
remotes file
"""

import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
from uuid import uuid4

import httpx2
import jwt
import pytest
from filelock import FileLock

from Pytre_Core import remotes as remotes_module
from Pytre_Core.remote_address import RemoteAddress, REMOTES_CIPHER
from Pytre_Core.remote_http import (
    RemoteRequestError,
)
from Pytre_Core.remotes import Remote, Remotes
from tests.unit.core.remotes.fakes import (
    FakeResponse,
    status_error,
    make_token,
    write_remotes_file,
    read_remotes_file,
)


# ================================================================================
# Refresh token shared by the instances of the client, under the lock of the remotes file
# ================================================================================


def _new_refresh_token() -> str:
    payload = {"sub": "alice", "jti": uuid4().hex, "exp": datetime.now(timezone.utc) + timedelta(days=30)}
    return jwt.encode(payload, "test-secret-at-least-32-bytes-long", algorithm="HS256")


class _RotatingServer:
    """Rotation of the refresh tokens as Pytre_Server does it: /refresh accepts the current token only and answers a
    new one, a token already spent is a reuse (401, the session is revoked). /login opens a new session."""

    def __init__(self, monkeypatch, delay: float = 0.0) -> None:
        self.current: str = _new_refresh_token()
        self.routes: list[str] = []
        self.reused: bool = False
        self._delay = delay
        monkeypatch.setattr(httpx2, "post", self.post)

    def post(self, url: str, json: dict, timeout: float) -> FakeResponse:
        route = url.rsplit("/", 1)[-1]
        self.routes.append(route)
        time.sleep(self._delay)

        if route == "refresh" and json["refresh_token"] != self.current:
            self.reused = True
            error = status_error(401)
            return FakeResponse({"detail": "Refresh token reused"}, status_code=401, status_error=error)

        self.current = _new_refresh_token()
        return FakeResponse({"refresh_token": self.current, "access_token": make_token()})


def _instances_sharing(remotes_file, address: RemoteAddress, count: int = 2) -> list[Remote]:
    """The remote of `address` in `count` instances of the client started on the same remotes file"""
    write_remotes_file(remotes_file, [address])
    return [Remotes(remotes_file).remotes_dict[address.uuid] for _ in range(count)]


def _stored_token(remotes_file, address: RemoteAddress) -> str:
    return REMOTES_CIPHER.decrypt(read_remotes_file(remotes_file)[address.uuid]["token"])


def _lock_file(remotes_file) -> str:
    return str(remotes_file.with_name(f"{remotes_file.name}.lock"))


@pytest.mark.unit
def test_two_instances_renew_one_after_the_other_without_reusing_a_token(address, remotes_file, monkeypatch):
    server = _RotatingServer(monkeypatch)
    address.refresh_token = server.current
    first, second = _instances_sharing(remotes_file, address)

    first.login()
    second.login()  # its own copy of the token was spent by the first one: the file's is used

    assert server.routes == ["refresh", "refresh"]
    assert server.reused is False
    assert second.address.refresh_token == server.current
    assert _stored_token(remotes_file, address) == server.current


@pytest.mark.unit
def test_two_instances_renewing_at_once_never_reuse_a_token(address, remotes_file, monkeypatch):
    server = _RotatingServer(monkeypatch, delay=0.2)  # the other instance asks meanwhile
    address.refresh_token = server.current
    instances = _instances_sharing(remotes_file, address)
    threads = [threading.Thread(target=remote.login) for remote in instances]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert server.routes == ["refresh", "refresh"]
    assert server.reused is False
    assert _stored_token(remotes_file, address) == server.current


@pytest.mark.unit
def test_saving_the_remotes_keeps_the_token_another_instance_renewed(address, remotes_file, monkeypatch):
    server = _RotatingServer(monkeypatch)
    address.refresh_token = server.current
    first, second = _instances_sharing(remotes_file, address)
    first.login()

    second.address.description = "Renamed"
    assert second.remotes is not None
    assert second.remotes.save_remotes() is True

    assert _stored_token(remotes_file, address) == server.current
    assert second.address.refresh_token == server.current  # taken by the instance that saved


@pytest.mark.unit
def test_a_token_whose_save_failed_is_the_one_sent_at_the_next_renewal(address, remotes_file, monkeypatch):
    """The file still holds the token spent to get it: sending that one would have the session revoked"""
    server = _RotatingServer(monkeypatch)
    address.refresh_token = server.current
    (remote,) = _instances_sharing(remotes_file, address, count=1)

    with monkeypatch.context() as m:
        m.setattr(remotes_module.json, "dump", Mock(side_effect=OSError("disk full")))
        remote.login()
    remote.address.access_token = ""
    remote.login()

    assert server.routes == ["refresh", "refresh"]
    assert server.reused is False
    assert _stored_token(remotes_file, address) == server.current


@pytest.mark.unit
def test_a_busy_remotes_file_stops_the_renewal_before_any_request(address, remotes_file, monkeypatch):
    server = _RotatingServer(monkeypatch)
    address.refresh_token = server.current
    (remote,) = _instances_sharing(remotes_file, address, count=1)
    assert remote.remotes is not None
    remote.remotes.file_lock.timeout = 0.2

    with FileLock(_lock_file(remotes_file)):  # held by another instance
        with pytest.raises(RemoteRequestError, match="Remotes file busy"):
            remote.login()
        assert remote.remotes.save_remotes() is False
        assert remote.remotes.load_remotes() is False

    assert server.routes == []
    assert remote.remotes.remotes_dict[address.uuid] is remote  # not reloaded


@pytest.mark.unit
def test_the_lock_held_by_another_process_is_released_when_it_ends(address, remotes_file, monkeypatch):
    server = _RotatingServer(monkeypatch)
    address.refresh_token = server.current
    (remote,) = _instances_sharing(remotes_file, address, count=1)
    assert remote.remotes is not None
    remote.remotes.file_lock.timeout = 0.2

    script = "import sys\nfrom filelock import FileLock\n"
    script += "with FileLock(sys.argv[1]):\n    print('locked', flush=True)\n    sys.stdin.read()\n"
    process = subprocess.Popen(
        [sys.executable, "-c", script, _lock_file(remotes_file)], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == b"locked"

        with pytest.raises(RemoteRequestError, match="Remotes file busy"):
            remote.login()
    finally:
        process.kill()  # never released by the process itself: by the system once it's ended
        process.wait(timeout=5)

    remote.login()

    assert server.routes == ["refresh"]


@pytest.mark.unit
def test_a_remote_without_collection_renews_without_the_lock(address, monkeypatch):
    """The remote rebuilt in the process of an execution: no remotes file, see RemoteServer.deserialize()"""
    server = _RotatingServer(monkeypatch)
    address.refresh_token = server.current

    Remote(None, address).login()

    assert server.routes == ["refresh"]
    assert address.refresh_token == server.current
