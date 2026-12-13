"""
Tests for Pytre_Core/remotes.py: the collection of the remotes, their file and their CSV import / export
"""

import logging

import httpx2
import pytest

from Pytre_Core.app_folders import get_config_folder
from Pytre_Core.remote_address import REMOTES_CIPHER, RemoteAddress
from Pytre_Core.remotes import MANAGED_REMOTES_FILENAME, REMOTES_FILENAME, Remote, Remotes
from tests.unit.core.remotes.fakes import (
    FakeResponse,
    read_remotes_file,
    servers_payload,
    write_remotes_file,
)


def _comparable(address_dict: dict) -> dict:
    """`address_dict` (RemoteAddress.to_dict()) with its secrets decrypted: each encryption gives a different text"""
    decrypted = {key: REMOTES_CIPHER.decrypt(address_dict[key]) for key in ("encrypted_pwd", "token")}
    return address_dict | decrypted


# ================================================================================
# Remote construction
# ================================================================================


@pytest.mark.unit
def test_remote_init_does_not_call_http_when_load_is_false(address, remotes, monkeypatch):
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: pytest.fail("httpx2.get should not be called"))

    remote = Remote(remotes, address=address, load=False)

    assert remote.servers == []


@pytest.mark.unit
def test_remote_init_with_load_true_fetches_servers(address, remotes, monkeypatch, auto_login_ok):
    payload = servers_payload([{"id": "s1", "description": "Server 1"}])
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse(payload, status_code=200))

    remote = Remote(remotes, address=address, load=True)

    assert [s.id_on_remote for s in remote.servers] == ["s1"]


# ================================================================================
# Remote.save / Remote.delete without a Remotes collection
# ================================================================================


@pytest.mark.unit
def test_save_raises_runtime_error_when_remotes_is_none(address):
    """The hollow Remote(None, address) built by RemoteServer.deserialize() must never be
    saved/deleted - it only exists to carry an address across the execution round-trip."""
    with pytest.raises(RuntimeError):
        Remote(None, address).save()


@pytest.mark.unit
def test_delete_raises_runtime_error_when_remotes_is_none(address):
    with pytest.raises(RuntimeError):
        Remote(None, address).delete()


# ================================================================================
# Remotes
# ================================================================================


@pytest.fixture
def no_remote_servers(monkeypatch):
    """Every remote reports an empty server list - avoids real HTTP calls for tests that
    aren't exercising refresh_servers() itself (already covered above)."""
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse([]))


@pytest.mark.unit
def test_remotes_init_without_remotes_is_empty(remotes_file):
    assert Remotes(remotes_file).remotes_dict == {}


@pytest.mark.unit
def test_remotes_init_builds_one_remote_per_address(no_remote_servers, remotes_file):
    addr1 = RemoteAddress(url="http://a", port=8000, username="alice")
    addr2 = RemoteAddress(url="http://b", port=8001, username="bob")
    write_remotes_file(remotes_file, [addr1, addr2])

    remotes = Remotes(remotes_file)

    assert {r.address.url for r in remotes.remotes_dict.values()} == {addr1.url, addr2.url}
    assert set(remotes.remotes_dict.keys()) == {addr1.uuid, addr2.uuid}


@pytest.mark.unit
def test_remotes_init_does_not_fetch_servers(monkeypatch, remotes_file):
    """Regression: Remotes.__init__ used to eagerly call get_all_servers(reload=True), a
    blocking HTTP round trip per configured remote done twice in a row at Pytre_Client
    startup (once here, once from App.refresh_servers() right after) - init must now only
    load the remotes list from the remotes json file, never touch the network."""
    addr = RemoteAddress(url="http://a", port=8000, username="alice")
    write_remotes_file(remotes_file, [addr])
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: pytest.fail("httpx2.get should not be called"))

    remotes = Remotes(remotes_file)

    assert remotes.servers_dict == {}
    assert next(iter(remotes.remotes_dict.values())).servers == []


@pytest.mark.unit
def test_get_all_servers_reload_refreshes_every_remote_and_merges_them(monkeypatch, remotes_file, auto_login_ok):
    addr1 = RemoteAddress(url="http://127.0.0.1", port=8000, username="alice", password="secret")
    addr2 = RemoteAddress(url="http://127.0.0.1", port=8001, username="bob", password="secret")
    write_remotes_file(remotes_file, [addr1, addr2])
    payload = servers_payload([{"id": "s1", "description": "Server 1"}])
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse(payload))

    remotes = Remotes(remotes_file)
    servers = remotes.get_all_servers(reload=True)

    assert all(len(r.servers) == 1 for r in remotes.remotes_dict.values())
    assert len(servers) == 2  # one "s1" server per remote, merged by RemoteServer.id (which disambiguates them)


@pytest.mark.unit
def test_get_all_servers_without_reload_assembles_from_current_state(monkeypatch, remotes_file, auto_login_ok):
    """No network call: assembles servers_dict from whatever each remote already holds in
    memory, rather than returning a possibly-empty separately-tracked cache."""
    addr = RemoteAddress(url="http://127.0.0.1", port=8000, username="alice", password="secret")
    write_remotes_file(remotes_file, [addr])
    payload = servers_payload([{"id": "s1", "description": "Server 1"}])
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse(payload))
    remotes = Remotes(remotes_file)
    remotes.get_all_servers(reload=True)  # populate remote.servers once, since init no longer does it

    monkeypatch.setattr(httpx2, "get", lambda **kwargs: pytest.fail("httpx2.get should not be called"))
    servers = remotes.get_all_servers()

    assert len(servers) == 1


@pytest.mark.unit
def test_get_all_remotes_with_reload_rereads_file(no_remote_servers, remotes_file):
    remotes = Remotes(remotes_file)
    assert remotes.remotes_dict == {}

    addr = RemoteAddress(url="http://a", port=8000, username="alice")
    write_remotes_file(remotes_file, [addr])

    result = remotes.get_all_remotes(reload=True)

    assert set(result.keys()) == {addr.uuid}


@pytest.mark.unit
def test_get_all_remotes_without_reload_does_not_reread_file(no_remote_servers, remotes_file):
    remotes = Remotes(remotes_file)

    addr = RemoteAddress(url="http://a", port=8000, username="alice")
    write_remotes_file(remotes_file, [addr])

    result = remotes.get_all_remotes()

    assert result == {}


# ================================================================================
# Remotes.find_remote_from_uuid / find_remote_from_id
# ================================================================================


@pytest.mark.unit
def test_find_remote_from_id_returns_matching_remote_case_insensitive(no_remote_servers, address, remotes_file):
    write_remotes_file(remotes_file, [address])
    remotes = Remotes(remotes_file)

    found = remotes.find_remote_from_id(address.id.upper())

    assert found is not None
    assert found.address.url == address.url


@pytest.mark.unit
def test_find_remote_from_id_returns_none_when_not_found(no_remote_servers, remotes_file):
    remotes = Remotes(remotes_file)

    assert remotes.find_remote_from_id("unknown") is None


@pytest.mark.unit
def test_find_remote_from_uuid_returns_matching_remote(no_remote_servers, address, remotes_file):
    write_remotes_file(remotes_file, [address])
    remotes = Remotes(remotes_file)

    found = remotes.find_remote_from_uuid(address.uuid)

    assert found is not None
    assert found.address.url == address.url


@pytest.mark.unit
def test_find_remote_from_uuid_returns_none_when_not_found(no_remote_servers, remotes_file):
    remotes = Remotes(remotes_file)

    assert remotes.find_remote_from_uuid("unknown") is None


# ================================================================================
# Remote.save
# ================================================================================


@pytest.mark.unit
def test_save_adds_new_remote(no_remote_servers, address, remotes_file):
    remotes = Remotes(remotes_file)
    remote = Remote(remotes, address)

    remote.save()

    assert [r.address.id for r in remotes.remotes_dict.values()] == [address.id]
    saved = read_remotes_file(remotes_file)
    assert {k: _comparable(v) for k, v in saved.items()} == {
        address.uuid: _comparable({k: v for k, v in address.to_dict().items() if k != "uuid"})
    }


@pytest.mark.unit
def test_save_raises_if_new_remote_id_collides_with_existing(no_remote_servers, address, remotes_file):
    """A brand new remote (a different uuid) whose id collides with one already configured
    must be rejected, not silently added as a duplicate."""
    write_remotes_file(remotes_file, [address])
    remotes = Remotes(remotes_file)
    colliding = Remote(remotes, RemoteAddress(url=address.url, port=address.port, username=address.username))

    with pytest.raises(LookupError):
        colliding.save()


@pytest.mark.unit
def test_save_overwrites_entry_with_same_uuid_after_editing_host(no_remote_servers, address, remotes_file):
    """Regression: editing host/port/username changes .id but must not change .uuid -
    save() must still find and replace the original entry by uuid, not create a duplicate
    (this used to fail two different ways: uuid not surviving a reload, and save() only
    inserting when no match was found instead of always overwriting by uuid)."""
    write_remotes_file(remotes_file, [address])
    remotes = Remotes(remotes_file)
    found = remotes.find_remote_from_uuid(address.uuid)
    assert found is not None

    found.address.url = "http://new-host"
    found.address.description = "Updated"
    found.save()

    assert len(remotes.remotes_dict) == 1
    saved = remotes.remotes_dict[address.uuid]
    assert saved.address.url == "http://new-host"
    assert saved.address.description == "Updated"


@pytest.mark.unit
def test_save_with_reload_false_does_not_replace_the_in_memory_remotes_dict(no_remote_servers, address, remotes_file):
    """Regression (Lot 7): save() used to always reload remotes_dict from disk first, replacing
    every Remote instance currently held in memory - deadly when called from inside code that's
    iterating remotes_dict itself (Remote.login() persisting a rotated token from inside
    Remotes.get_all_servers(reload=True)'s own loop silently corrupted that same iteration).
    reload=False must leave remotes_dict's existing dict object and Remote instances untouched."""
    remotes = Remotes(remotes_file)
    remote = Remote(remotes, address)
    remotes.remotes_dict[address.uuid] = remote
    before = remotes.remotes_dict

    remote.save(reload=False)

    assert remotes.remotes_dict is before  # same dict object, never replaced
    assert remotes.remotes_dict[address.uuid] is remote  # same Remote instance, never replaced


@pytest.mark.unit
def test_save_with_reload_false_still_checks_for_id_collisions_against_current_memory(
    no_remote_servers, address, remotes_file
):
    """reload=False skips re-reading remotes_dict from disk, but the id-collision check itself
    still runs - just against whatever is already in memory, which is enough since the only
    caller using reload=False (Remote.login()) never changes url/port/username anyway."""
    remotes = Remotes(remotes_file)
    remotes.remotes_dict[address.uuid] = Remote(remotes, address)
    colliding = Remote(remotes, RemoteAddress(url=address.url, port=address.port, username=address.username))
    remotes.remotes_dict[colliding.uuid] = colliding

    with pytest.raises(LookupError):
        colliding.save(reload=False)


# ================================================================================
# Remote.delete
# ================================================================================


@pytest.mark.unit
def test_delete_removes_matching_remote(no_remote_servers, address, remotes_file):
    write_remotes_file(remotes_file, [address])
    remotes = Remotes(remotes_file)
    remote = remotes.find_remote_from_uuid(address.uuid)
    assert remote is not None

    remote.delete()

    assert remotes.remotes_dict == {}
    assert read_remotes_file(remotes_file) == {}


@pytest.mark.unit
def test_delete_raises_if_not_found(no_remote_servers, address, remotes_file):
    remotes = Remotes(remotes_file)
    orphan = Remote(remotes, address)  # never saved, its uuid is unknown to remotes

    with pytest.raises(LookupError):
        orphan.delete()


# ================================================================================
# Remotes.csv_import / csv_export
# ================================================================================


@pytest.mark.unit
def test_csv_import_rejects_multi_character_delimiter(no_remote_servers, tmp_path, remotes_file):
    remotes = Remotes(remotes_file)
    csv_file = tmp_path / "remotes.csv"
    csv_file.write_text("url;port;username;description\n", encoding="utf-8-sig")

    with pytest.raises(ValueError, match="single character"):
        remotes.csv_import(csv_file, delimiter=";;")


@pytest.mark.unit
def test_csv_import_raises_if_file_missing(no_remote_servers, tmp_path, remotes_file):
    remotes = Remotes(remotes_file)

    with pytest.raises(FileNotFoundError):
        remotes.csv_import(tmp_path / "missing.csv")


@pytest.mark.unit
def test_csv_import_raises_if_columns_missing(no_remote_servers, tmp_path, remotes_file):
    remotes = Remotes(remotes_file)
    csv_file = tmp_path / "remotes.csv"
    csv_file.write_text("url;port\nhttp://a;8000\n", encoding="utf-8-sig")

    with pytest.raises(ValueError, match="Missing columns"):
        remotes.csv_import(csv_file)


@pytest.mark.unit
def test_csv_import_adds_new_remotes_and_persists(no_remote_servers, tmp_path, remotes_file):
    remotes = Remotes(remotes_file)
    csv_file = tmp_path / "remotes.csv"
    csv_file.write_text(
        "url;port;username;description\nhttp://a;8000;alice;Remote A\nhttp://b;8001;bob;Remote B\n",
        encoding="utf-8-sig",
    )

    remotes.csv_import(csv_file)

    assert sorted(r.address.url for r in remotes.remotes_dict.values()) == ["http://a", "http://b"]
    assert len(read_remotes_file(remotes_file)) == 2  # persisted


@pytest.mark.unit
def test_csv_import_skips_invalid_rows(no_remote_servers, tmp_path, remotes_file):
    remotes = Remotes(remotes_file)
    csv_file = tmp_path / "remotes.csv"
    csv_file.write_text(
        "url;port;username;description\nhttp://a;8000;alice;Remote A\n;8001;bob;Remote B\n",
        encoding="utf-8-sig",
    )

    remotes.csv_import(csv_file)

    assert [r.address.url for r in remotes.remotes_dict.values()] == ["http://a"]


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_row",
    ["http://b;8001;bob;s3cret", "http://b;8001;bob;Remote; B;s3cret;extra"],
    ids=["missing-value", "extra-value"],
)
def test_csv_import_ignores_a_row_not_matching_the_header(no_remote_servers, tmp_path, remotes_file, caplog, bad_row):
    """A missing delimiter would put the password into the description, shown in clear: the row is refused"""
    remotes = Remotes(remotes_file)
    csv_file = tmp_path / "remotes.csv"
    csv_file.write_text(
        f"url;port;username;description;password\nhttp://a;8000;alice;Remote A;pwd\n{bad_row}\n",
        encoding="utf-8-sig",
    )

    with caplog.at_level(logging.WARNING):
        remotes.csv_import(csv_file)

    assert [r.address.url for r in remotes.remotes_dict.values()] == ["http://a"]
    assert any("Row 3 ignored: its number of values doesn't match the header's" in r.message for r in caplog.records)


@pytest.mark.unit
def test_csv_import_updates_existing_remote_matching_id(no_remote_servers, address, tmp_path, remotes_file):
    """Import is an upsert: a CSV row whose id matches an existing remote replaces it (and
    keeps its uuid, see Remotes.csv_import), it isn't just ignored in favor of the entry
    already configured, nor added as a second entry under a new uuid."""
    write_remotes_file(remotes_file, [address])
    remotes = Remotes(remotes_file)
    csv_file = tmp_path / "remotes.csv"
    csv_file.write_text(
        f"url;port;username;description\n{address.url};{address.port};{address.username};Updated\n",
        encoding="utf-8-sig",
    )

    remotes.csv_import(csv_file)

    assert len(remotes.remotes_dict) == 1
    updated = remotes.remotes_dict[address.uuid]
    assert updated.address.description == "Updated"


@pytest.mark.unit
def test_csv_import_keeps_existing_password_when_row_has_none(no_remote_servers, tmp_path, remotes_file):
    """A CSV row without a password column (or with the column present but empty) must not
    wipe out an already-configured password for that remote - only a non-empty password/
    encrypted_pwd value should ever replace it."""
    address = RemoteAddress(url="http://a", port=8000, username="alice", password="s3cret")
    write_remotes_file(remotes_file, [address])
    remotes = Remotes(remotes_file)
    csv_file = tmp_path / "remotes.csv"
    csv_file.write_text(
        f"url;port;username;description\n{address.url};{address.port};{address.username};Updated\n",
        encoding="utf-8-sig",
    )

    remotes.csv_import(csv_file)

    updated = remotes.remotes_dict[address.uuid]
    assert updated.address.password == "s3cret"


@pytest.mark.unit
def test_csv_import_replaces_password_when_row_has_one(no_remote_servers, tmp_path, remotes_file):
    address = RemoteAddress(url="http://a", port=8000, username="alice", password="old-pwd")
    write_remotes_file(remotes_file, [address])
    remotes = Remotes(remotes_file)
    csv_file = tmp_path / "remotes.csv"
    csv_file.write_text(
        f"url;port;username;password;description\n{address.url};{address.port};{address.username};new-pwd;Updated\n",
        encoding="utf-8-sig",
    )

    remotes.csv_import(csv_file)

    updated = remotes.remotes_dict[address.uuid]
    assert updated.address.password == "new-pwd"


@pytest.mark.unit
def test_csv_export_rejects_multi_character_delimiter(no_remote_servers, tmp_path, remotes_file):
    remotes = Remotes(remotes_file)

    with pytest.raises(ValueError, match="single character"):
        remotes.csv_export(tmp_path / "out.csv", delimiter=";;")


@pytest.mark.unit
def test_csv_export_raises_if_file_exists_and_overwrite_is_false(no_remote_servers, tmp_path, remotes_file):
    remotes = Remotes(remotes_file)
    existing = tmp_path / "out.csv"
    existing.write_text("")

    with pytest.raises(FileExistsError):
        remotes.csv_export(existing, overwrite=False)


@pytest.mark.unit
def test_csv_export_writes_current_remotes(no_remote_servers, address, tmp_path, remotes_file):
    write_remotes_file(remotes_file, [address])
    remotes = Remotes(remotes_file)
    out_file = tmp_path / "out.csv"

    remotes.csv_export(out_file, overwrite=True)

    content = out_file.read_text(encoding="utf-8-sig")
    assert "url;port;username;encrypted_pwd;allow_unsecure_channel;description" in content
    assert f"{address.url};{address.port};{address.username};" in content
    assert f";{address.description}" in content


@pytest.mark.unit
def test_csv_export_import_round_trips_allow_unsecure_channel(no_remote_servers, tmp_path, remotes_file):
    """Regression: allow_unsecure_channel used to be silently dropped by csv_export() - a
    remote exported then re-imported (e.g. as a backup/migration) would lose the setting."""
    address = RemoteAddress(url="http://a", port=8000, username="alice", allow_unsecure_channel=True)
    write_remotes_file(remotes_file, [address])
    remotes = Remotes(remotes_file)
    csv_file = tmp_path / "out.csv"

    remotes.csv_export(csv_file, overwrite=True)
    remotes.csv_import(csv_file)

    reimported = remotes.remotes_dict[address.uuid]
    assert reimported.address.allow_unsecure_channel is True


# ================================================================================
# RemoteServer.execute - executions by jobs (/jobs)
# ================================================================================


@pytest.mark.unit
def test_remotes_default_to_the_file_of_the_user_config_folder():
    """Resolved when Remotes is built, not at import: follows the folder of the running platform"""
    assert Remotes().remotes_file == get_config_folder() / REMOTES_FILENAME


@pytest.mark.unit
def test_remotes_default_to_the_managed_file_of_the_install_folder(install_folder):
    assert Remotes().managed_file == install_folder / MANAGED_REMOTES_FILENAME
