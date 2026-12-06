"""
Fixtures shared by the tests of the remotes: plain HTTP allowed and the install folder isolated for every test, a
remote, its collection and one of its servers.
"""

from typing import Any

import httpx2
import pytest

from Pytre_Core.remote_address import RemoteAddress
from Pytre_Core.remotes import MANAGED_REMOTES_FILENAME, Remote, RemoteServer, Remotes
from tests.unit.core.remotes.fakes import (
    FakeResponse,
)


@pytest.fixture(autouse=True)
def plain_http_policy_allowed(monkeypatch):
    """No test depends on a Pytre.policy.json lying next to the code, nor on the cached policy of another test: plain
    HTTP to remotes is allowed unless a test monkeypatches plain_http_allowed() to say otherwise."""
    monkeypatch.setattr("Pytre_Core.remotes.plain_http_allowed", lambda: True)


@pytest.fixture(autouse=True)
def install_folder(tmp_path_factory, monkeypatch) -> Any:
    """Folder of the remotes deployed by the administrator, isolated per test: no test reads a Pytre.remotes.json
    lying next to the code. Kept out of tmp_path, which tests may expect empty."""
    folder = tmp_path_factory.mktemp("install")
    monkeypatch.setattr("Pytre_Core.remotes.get_install_folder", lambda: folder)
    return folder


@pytest.fixture
def auto_login_ok(monkeypatch):
    """Makes any Remote.login() call succeed via a full /login round trip, without caring
    about the two-tier refresh/login mechanics themselves (covered separately near
    Remote.login()) - lets tests focus on what happens once a Remote is authenticated."""
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: FakeResponse({"refresh_token": "r1", "access_token": "a1"}))


@pytest.fixture
def address() -> RemoteAddress:
    """Loopback host so login()'s HTTPS-or-local gate doesn't get in the way of tests that
    aren't specifically about that gate - see the dedicated tests near Remote.login(). A saved
    password, as login() never calls /login without one."""
    return RemoteAddress(url="http://127.0.0.1", port=8000, username="alice", password="secret")


@pytest.fixture
def remotes_file(tmp_path) -> Any:
    """Path to a remotes json file, isolated per test - never touches the real
    ~/Pytre/Pytre_Remotes.json. Doesn't need to exist: Remotes/load_remotes() handle a
    missing file as an empty collection, same as a fresh install."""
    return tmp_path / "remotes.json"


@pytest.fixture
def remotes(remotes_file) -> Remotes:
    """Empty Remotes collection - only used as the required back-reference for Remote(),
    not exercised directly by tests that don't need real persistence."""
    return Remotes(remotes_file)


@pytest.fixture
def remote_server(address, remotes) -> RemoteServer:
    remote = Remote(remotes, address)
    return RemoteServer(id="SRV1", description="Server 1", remote=remote)


@pytest.fixture
def managed_file(install_folder) -> Any:
    """Pytre.remotes.json of the install folder, absent until a test writes it"""
    return install_folder / MANAGED_REMOTES_FILENAME
