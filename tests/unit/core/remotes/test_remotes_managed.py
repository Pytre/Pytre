"""
Tests for Pytre_Core/remotes.py: remotes deployed by the administrator
"""

import json
import logging

import pytest

from Pytre_Core.remote_address import LOCAL_SIGN_IN_URL, RemoteAddress
from Pytre_Core.remote_http import (
    RemoteAuthError,
    RemoteLocalSignInError,
    RemoteRequestError,
    RemoteSsoRequiredError,
)
from Pytre_Core.remotes import Remote, Remotes
from Pytre_Core.users import AuthType, Users
from tests.unit.core.remotes.fakes import (
    make_token,
    write_remotes_file,
    read_remotes_file,
)


# ================================================================================
# Remotes deployed by the administrator
# ================================================================================


@pytest.fixture
def session_username(monkeypatch) -> str:
    username = "DOMAIN\\bob"
    monkeypatch.setattr(Users, "get_current_username", staticmethod(lambda: username))
    return username


def _write_managed_file(path, entries: dict, encoding: str = "utf-8") -> None:
    path.write_text(json.dumps(entries), encoding=encoding)


_DEPLOYED_A = {"url": "https://a.example.com", "port": 443, "description": "Remote A", "auth_method": "basic"}


@pytest.mark.unit
@pytest.mark.parametrize(
    "error, ask_for_login, expected",
    [
        (RemoteAuthError("refused"), True, True),
        (RemoteSsoRequiredError("expired"), True, True),
        (RemoteAuthError("refused"), False, False),
        (RemoteRequestError("unreachable"), True, False),
        (RemoteLocalSignInError("refused"), True, False),  # no password or IdP can help a Local remote
        (None, True, False),
    ],
)
def test_asking_for_login_selects_the_remotes_refused_for_lack_of_session(remotes, error, ask_for_login, expected):
    remote = Remote(remotes, RemoteAddress(url="http://a", port=8000, username="alice", ask_for_login=ask_for_login))
    remote.last_error = error
    remotes.remotes_dict = {remote.uuid: remote}

    assert (remotes.asking_for_login() == [remote]) is expected


@pytest.mark.unit
def test_sync_managed_adds_a_deployed_remote_with_the_session_username(remotes_file, managed_file, session_username):
    _write_managed_file(managed_file, {"prod": _DEPLOYED_A})

    remotes = Remotes(remotes_file)

    [remote] = remotes.remotes_dict.values()
    assert remote.managed is True
    assert remote.address.username == session_username
    assert remote.address.description == "Remote A"
    assert remote.address.ask_for_login is True
    assert [v["managed"] for v in read_remotes_file(remotes_file).values()] == [True]  # saved at once


@pytest.mark.unit
def test_sync_managed_signs_a_deployed_local_remote_in_to_this_machine(remotes_file, managed_file):
    """The administrator may write the server's address for a Local remote: it's still deployed, to this machine"""
    deployed = {"url": "https://pytre.example.com", "port": 8000, "auth_method": "local"}
    deployed["allow_unsecure_channel"] = True
    _write_managed_file(managed_file, {"rds": deployed})

    remotes = Remotes(remotes_file)

    [remote] = remotes.remotes_dict.values()
    assert remote.managed is True
    assert remote.address.auth_method is AuthType.LOCAL
    assert (remote.address.url, remote.address.allow_unsecure_channel) == (LOCAL_SIGN_IN_URL, False)


@pytest.mark.unit
@pytest.mark.parametrize("username, expected", [("carol", "carol"), ("", "DOMAIN\\bob")])
def test_sync_managed_uses_the_username_of_the_file_if_any(
    remotes_file, managed_file, session_username, username, expected
):
    _write_managed_file(managed_file, {"prod": _DEPLOYED_A | {"username": username}})

    [remote] = Remotes(remotes_file).remotes_dict.values()

    assert remote.address.username == expected


@pytest.mark.unit
def test_sync_managed_updates_the_fields_of_the_file_and_keeps_the_user_ones(remotes_file, managed_file):
    token = make_token()
    address = RemoteAddress(
        url="https://a.example.com",
        port=443,
        username="alice",
        password="secret",
        refresh_token=token,
        description="Old",
        managed=True,
        ask_for_login=False,
    )
    write_remotes_file(remotes_file, [address])
    _write_managed_file(managed_file, {"prod": _DEPLOYED_A | {"allow_unsecure_channel": True, "username": "carol"}})

    [remote] = Remotes(remotes_file).remotes_dict.values()

    assert remote.uuid == address.uuid
    assert (remote.address.description, remote.address.allow_unsecure_channel) == ("Remote A", True)
    assert (remote.address.username, remote.address.password) == ("alice", "secret")
    assert remote.address.refresh_token == token  # same server and auth method: the session is kept
    assert remote.address.ask_for_login is False


@pytest.mark.unit
def test_sync_managed_clears_the_tokens_when_the_auth_method_changes(remotes_file, managed_file):
    address = RemoteAddress(
        url="https://a.example.com", port=443, username="alice", refresh_token=make_token(), managed=True
    )
    write_remotes_file(remotes_file, [address])
    _write_managed_file(managed_file, {"prod": _DEPLOYED_A | {"auth_method": "oidc"}})

    [remote] = Remotes(remotes_file).remotes_dict.values()

    assert remote.uuid == address.uuid
    assert remote.address.auth_method is AuthType.OIDC
    assert remote.address.refresh_token == ""


@pytest.mark.unit
def test_sync_managed_replaces_a_remote_whose_port_changed(remotes_file, managed_file, session_username):
    """A remote is identified by its url and port: another port is another remote"""
    address = RemoteAddress(
        url="https://a.example.com", port=443, username="alice", refresh_token=make_token(), managed=True
    )
    write_remotes_file(remotes_file, [address])
    _write_managed_file(managed_file, {"prod": _DEPLOYED_A | {"port": 8443}})

    [remote] = Remotes(remotes_file).remotes_dict.values()

    assert remote.uuid != address.uuid
    assert remote.address.port == 8443
    assert (remote.address.username, remote.address.refresh_token) == (session_username, "")


@pytest.mark.unit
def test_sync_managed_adopts_the_user_remote_of_the_same_server(remotes_file, managed_file, session_username):
    address = RemoteAddress(url="https://A.example.com/", port=443, username="alice", password="secret")
    write_remotes_file(remotes_file, [address])
    _write_managed_file(managed_file, {"prod": _DEPLOYED_A})

    [remote] = Remotes(remotes_file).remotes_dict.values()

    assert remote.uuid == address.uuid
    assert remote.managed is True
    assert (remote.address.username, remote.address.password) == ("alice", "secret")
    assert remote.address.url == "https://a.example.com"


@pytest.mark.unit
def test_sync_managed_adopts_the_user_remote_of_the_same_id_first(remotes_file, managed_file):
    other = RemoteAddress(url="https://a.example.com", port=443, username="admin")
    same = RemoteAddress(url="https://a.example.com", port=443, username="carol")
    write_remotes_file(remotes_file, [other, same])
    _write_managed_file(managed_file, {"prod": _DEPLOYED_A | {"username": "carol"}})

    remotes = Remotes(remotes_file)

    assert {r.address.username: r.managed for r in remotes.remotes_dict.values()} == {"admin": False, "carol": True}


@pytest.mark.unit
def test_sync_managed_removes_the_remotes_no_longer_deployed(remotes_file, managed_file):
    gone = RemoteAddress(url="https://gone.example.com", port=443, username="alice", managed=True)
    own = RemoteAddress(url="https://own.example.com", port=443, username="alice")
    write_remotes_file(remotes_file, [gone, own])
    _write_managed_file(managed_file, {"prod": _DEPLOYED_A})

    remotes = Remotes(remotes_file)

    assert sorted(r.address.url for r in remotes.remotes_dict.values()) == [
        "https://a.example.com",
        "https://own.example.com",
    ]
    assert gone.uuid not in read_remotes_file(remotes_file)


@pytest.mark.unit
def test_sync_managed_removes_every_managed_remote_without_the_file(remotes_file):
    managed = RemoteAddress(url="https://a.example.com", port=443, username="alice", managed=True)
    own = RemoteAddress(url="https://own.example.com", port=443, username="alice")
    write_remotes_file(remotes_file, [managed, own])

    remotes = Remotes(remotes_file)

    assert list(remotes.remotes_dict) == [own.uuid]


@pytest.mark.unit
@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        json.dumps([_DEPLOYED_A]),
        json.dumps({"prod": _DEPLOYED_A, "broken": {"url": "https://b.example.com"}}),
        json.dumps({"prod": _DEPLOYED_A, "broken": "https://b.example.com"}),
    ],
    ids=["invalid_json", "not_an_object", "entry_without_port", "entry_not_an_object"],
)
def test_sync_managed_leaves_the_managed_remotes_unchanged_on_an_invalid_file(
    remotes_file, managed_file, caplog, content
):
    managed = RemoteAddress(url="https://gone.example.com", port=443, username="alice", managed=True)
    write_remotes_file(remotes_file, [managed])
    managed_file.write_text(content, encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        remotes = Remotes(remotes_file)

    assert list(remotes.remotes_dict) == [managed.uuid]
    assert any("deployed remotes left unchanged" in r.message for r in caplog.records)


@pytest.mark.unit
def test_sync_managed_never_reads_secrets_from_the_file(remotes_file, managed_file):
    """Values encrypted on another machine can't be decrypted: they must not even be read"""
    secrets = {"password": "clear", "encrypted_pwd": "not-a-fernet-token", "token": "not-a-fernet-token"}
    _write_managed_file(managed_file, {"prod": _DEPLOYED_A | secrets})

    [remote] = Remotes(remotes_file).remotes_dict.values()

    assert (remote.address.password, remote.address.refresh_token) == ("", "")


@pytest.mark.unit
def test_sync_managed_reads_a_file_with_a_byte_order_mark(remotes_file, managed_file):
    _write_managed_file(managed_file, {"prod": _DEPLOYED_A}, encoding="utf-8-sig")

    assert len(Remotes(remotes_file).remotes_dict) == 1


@pytest.mark.unit
def test_sync_managed_gives_a_new_uuid_to_a_key_already_used_by_a_user_remote(remotes_file, managed_file):
    own = RemoteAddress(url="https://own.example.com", port=443, username="alice")
    write_remotes_file(remotes_file, [own])
    _write_managed_file(managed_file, {own.uuid: _DEPLOYED_A})

    remotes = Remotes(remotes_file)

    assert len(remotes.remotes_dict) == 2
    assert remotes.remotes_dict[own.uuid].address.url == "https://own.example.com"


@pytest.mark.unit
def test_sync_managed_saves_nothing_when_nothing_changed(remotes_file, managed_file, monkeypatch):
    _write_managed_file(managed_file, {"prod": _DEPLOYED_A})
    remotes = Remotes(remotes_file)
    monkeypatch.setattr(remotes, "save_remotes", lambda: pytest.fail("nothing to save"))

    assert remotes.sync_managed() is False


@pytest.mark.unit
def test_sync_managed_never_overwrites_a_user_file_that_could_not_be_fully_read(remotes_file, managed_file):
    """Saving it would lose the remotes that couldn't be read"""
    own = RemoteAddress(url="https://own.example.com", port=443, username="alice")
    write_remotes_file(remotes_file, [own])
    data = read_remotes_file(remotes_file) | {"broken": {"url": "https://b.example.com"}}
    remotes_file.write_text(json.dumps(data), encoding="utf-8")
    _write_managed_file(managed_file, {"prod": _DEPLOYED_A})

    remotes = Remotes(remotes_file)

    assert list(remotes.remotes_dict) == [own.uuid]  # the readable remotes are loaded
    assert read_remotes_file(remotes_file) == data


@pytest.mark.unit
def test_csv_import_never_changes_a_managed_remote(tmp_path, remotes_file, managed_file, caplog):
    _write_managed_file(managed_file, {"prod": _DEPLOYED_A | {"username": "alice"}})
    remotes = Remotes(remotes_file)
    csv_file = tmp_path / "remotes.csv"
    csv_file.write_text(
        "url;port;username;description\nhttps://a.example.com;443;alice;Changed\n", encoding="utf-8-sig"
    )

    with caplog.at_level(logging.WARNING):
        remotes.csv_import(csv_file)

    [remote] = remotes.remotes_dict.values()
    assert (remote.managed, remote.address.description) == (True, "Remote A")
    assert any("is deployed by your administrator" in r.message for r in caplog.records)


@pytest.mark.unit
def test_csv_import_never_creates_a_managed_remote(tmp_path, remotes_file):
    remotes = Remotes(remotes_file)
    csv_file = tmp_path / "remotes.csv"
    csv_file.write_text("url;port;username;description;managed\nhttp://a;8000;alice;A;true\n", encoding="utf-8-sig")

    remotes.csv_import(csv_file)

    [remote] = remotes.remotes_dict.values()
    assert remote.managed is False


@pytest.mark.unit
def test_delete_refuses_a_managed_remote(remotes_file, managed_file):
    _write_managed_file(managed_file, {"prod": _DEPLOYED_A})
    remotes = Remotes(remotes_file)
    [remote] = remotes.remotes_dict.values()

    with pytest.raises(ValueError, match="deployed by your administrator"):
        remote.delete()

    assert remote.uuid in read_remotes_file(remotes_file)
