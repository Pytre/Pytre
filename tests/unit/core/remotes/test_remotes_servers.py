"""
Tests for Pytre_Core/remotes.py: SQL servers of a remote and their queries
"""

import json

import httpx2
import pytest

from Pytre_Core.remote_address import RemoteAddress
from Pytre_Core.remote_http import (
    RemoteAuthError,
    RemoteError,
    RemoteHTTPStatusError,
    RemoteInsecureChannelError,
    RemoteRequestError,
)
from Pytre_Core.remotes import Remote, RemoteServer
from Pytre_Core.user_prefs import DisplayFormat
from tests.unit.core.remotes.fakes import (
    FakeResponse,
    status_error,
    servers_payload,
    make_token,
    refused_over_plain_http,
)


# ================================================================================
# Remote.refresh_servers
# ================================================================================


@pytest.mark.unit
def test_refresh_servers_populates_servers_on_success(address, remotes, monkeypatch, auto_login_ok):
    servers_data = [{"id": "s1", "description": "Server 1"}, {"id": "s2", "description": "Server 2"}]
    payload = servers_payload(servers_data)
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse(payload, status_code=200))

    remote = Remote(remotes, address=address)
    result = remote.refresh_servers()

    assert result == remote.servers
    assert [s.id_on_remote for s in remote.servers] == ["s1", "s2"]
    assert all(s.remote is remote for s in remote.servers)
    assert remote.last_error is None


@pytest.mark.unit
def test_refresh_servers_populates_user_infos_on_success(address, remotes, monkeypatch, auto_login_ok):
    payload = servers_payload([], user_infos={"username": "alice", "admin": False})
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse(payload, status_code=200))

    remote = Remote(remotes, address=address)
    remote.refresh_servers()

    assert remote.user_infos == {"username": "alice", "admin": False}


@pytest.mark.unit
def test_refresh_servers_sends_correct_url_and_auth_header(address, remotes, monkeypatch):
    address.access_token = make_token()
    captured = {}

    def fake_get(url, params, headers, timeout):
        captured["url"] = url
        captured["headers"] = headers
        return FakeResponse(servers_payload([]), status_code=200)

    monkeypatch.setattr(httpx2, "get", fake_get)

    Remote(remotes, address=address).refresh_servers()

    assert captured["url"] == "http://127.0.0.1:8000/servers"
    assert captured["headers"] == {"Authorization": f"Bearer {address.access_token}"}


@pytest.mark.unit
def test_refresh_servers_keeps_previous_list_on_request_error(address, remotes, monkeypatch):
    """A valid access_token is required here so get_authenticated() GETs directly instead of
    calling login() first - otherwise the failure below would never actually be reached."""
    address.access_token = make_token()

    def fake_get(**kwargs):
        raise httpx2.ConnectError("boom")

    monkeypatch.setattr(httpx2, "get", fake_get)

    remote = Remote(remotes, address=address)
    remote.servers = [RemoteServer(id="old", description="Old", remote=remote)]

    result = remote.refresh_servers()

    assert result == remote.servers
    assert [s.id_on_remote for s in remote.servers] == ["old"]
    assert isinstance(remote.last_error, RemoteRequestError)


@pytest.mark.unit
def test_refresh_servers_keeps_previous_list_on_http_status_error(address, remotes, monkeypatch):
    address.access_token = make_token()
    error = status_error(500)
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse(status_code=200, status_error=error))

    remote = Remote(remotes, address=address)
    remote.servers = [RemoteServer(id="old", description="Old", remote=remote)]

    result = remote.refresh_servers()

    assert [s.id_on_remote for s in remote.servers] == ["old"]
    assert isinstance(remote.last_error, RemoteHTTPStatusError)


@pytest.mark.unit
def test_refresh_servers_keeps_previous_list_and_sets_remote_auth_error_on_relogin_failure(
    address, remotes, monkeypatch
):
    """A 401 on /servers triggers a relogin - if that relogin fails because credentials are
    invalid, refresh_servers() must surface it as RemoteAuthError (caught via the base
    RemoteError branch), not misreport it as a generic connectivity failure."""
    address.access_token = make_token()
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse(status_code=401))
    error = status_error(401)
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: FakeResponse(status_error=error))

    remote = Remote(remotes, address=address)
    remote.servers = [RemoteServer(id="old", description="Old", remote=remote)]

    result = remote.refresh_servers()

    assert result == remote.servers
    assert [s.id_on_remote for s in remote.servers] == ["old"]
    assert isinstance(remote.last_error, RemoteAuthError)


@pytest.mark.unit
def test_refresh_servers_success_clears_last_error(address, remotes, monkeypatch, auto_login_ok):
    remote = Remote(remotes, address=address)
    remote.last_error = RemoteError("previous failure")

    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse(servers_payload([]), status_code=200))
    remote.refresh_servers()

    assert remote.last_error is None


# ================================================================================
# RemoteServer.get_serialized_queries
# ================================================================================


@pytest.mark.unit
def test_get_serialized_queries_populates_on_success(remote_server, monkeypatch, auto_login_ok):
    queries_data = [{"name": "Q1"}, {"name": "Q2"}]
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse(queries_data, status_code=200))

    result = remote_server.get_serialized_queries(DisplayFormat())

    assert result == queries_data
    assert remote_server.serialized_queries == queries_data
    assert remote_server.last_error is None


@pytest.mark.unit
def test_get_serialized_queries_sends_server_id_and_auth_header(remote_server, monkeypatch):
    remote_server.address.access_token = make_token()
    captured = {}

    def fake_get(url, params, headers, timeout):
        captured["url"] = url
        captured["params"] = params
        captured["headers"] = headers
        return FakeResponse([], status_code=200)

    monkeypatch.setattr(httpx2, "get", fake_get)

    remote_server.get_serialized_queries(DisplayFormat())

    assert captured["url"] == "http://127.0.0.1:8000/queries"
    assert captured["params"] == {
        "server_id": "SRV1",
        "display_format": json.dumps({"date_format": "%d/%m/%Y", "decimal_separator": ","}),
    }
    assert captured["headers"] == {"Authorization": f"Bearer {remote_server.address.access_token}"}


@pytest.mark.unit
def test_get_serialized_queries_keeps_previous_list_on_request_error(remote_server, monkeypatch):
    """A valid access_token is required here so get_authenticated() GETs directly instead of
    calling login() first - otherwise the failure below would never actually be reached."""
    remote_server.address.access_token = make_token()

    def fake_get(**kwargs):
        raise httpx2.ConnectError("boom")

    monkeypatch.setattr(httpx2, "get", fake_get)
    remote_server.serialized_queries = [{"name": "old"}]

    result = remote_server.get_serialized_queries(DisplayFormat())

    assert result == [{"name": "old"}]
    assert isinstance(remote_server.last_error, RemoteRequestError)


@pytest.mark.unit
def test_get_serialized_queries_keeps_previous_list_on_http_status_error(remote_server, monkeypatch):
    remote_server.address.access_token = make_token()
    error = status_error(500)
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse(status_code=200, status_error=error))
    remote_server.serialized_queries = [{"name": "old"}]

    result = remote_server.get_serialized_queries(DisplayFormat())

    assert result == [{"name": "old"}]
    assert isinstance(remote_server.last_error, RemoteHTTPStatusError)


@pytest.mark.unit
def test_get_serialized_queries_keeps_previous_list_and_sets_remote_auth_error_on_relogin_failure(
    remote_server, monkeypatch
):
    """A 401 on /queries triggers a relogin - if that relogin fails because credentials are
    invalid, get_serialized_queries() must surface it as RemoteAuthError (caught via the base
    RemoteError branch), not misreport it as a generic connectivity failure."""
    remote_server.address.access_token = make_token()
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse(status_code=401))
    error = status_error(401)
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: FakeResponse(status_error=error))
    remote_server.serialized_queries = [{"name": "old"}]

    result = remote_server.get_serialized_queries(DisplayFormat())

    assert result == [{"name": "old"}]
    assert isinstance(remote_server.last_error, RemoteAuthError)


# ================================================================================
# RemoteServer construction / properties
# ================================================================================


@pytest.mark.unit
def test_remote_server_address_property_delegates_to_remote(address, remotes):
    remote = Remote(remotes, address)
    server = RemoteServer(id="SRV1", description="Server 1", remote=remote)

    assert server.address is remote.address


@pytest.mark.unit
def test_remote_server_auth_headers_delegates_to_remote(address, remotes):
    address.access_token = "abc123"
    remote = Remote(remotes, address)
    server = RemoteServer(id="SRV1", description="Server 1", remote=remote)

    assert server._auth_headers == {"Authorization": "Bearer abc123"}


@pytest.mark.unit
def test_remote_server_id_combines_id_on_remote_and_remote_address_id(address, remotes):
    """RemoteServer.id disambiguates servers sharing the same id_on_remote across different
    remotes, once merged into a flat list client-side."""
    remote = Remote(remotes, address)
    server = RemoteServer(id="SRV1", description="Server 1", remote=remote)

    assert server.id == f"SRV1|{address.id}"


# ================================================================================
# RemoteServer.serialize / deserialize
# ================================================================================


@pytest.mark.unit
def test_remote_server_serialize(address, remotes):
    address.access_token = "access-1"
    remote = Remote(remotes, address)
    server = RemoteServer(id="SRV1", description="Server 1", remote=remote)

    data = server.serialize()

    assert data == {
        "id_on_remote": "SRV1",
        "description": "Server 1",
        "address": {key: value for key, value in address.to_dict().items() if key not in ("encrypted_pwd", "token")},
        "access_token": "access-1",
        "user_infos": None,
    }


@pytest.mark.unit
def test_remote_server_serialized_for_an_execution_carries_no_secret(address, remotes):
    """The execution process gets the access token only: it can neither sign in nor refresh, only the process of the
    UI renews tokens - a refresh from both would have the session revoked as stolen"""
    address.refresh_token = make_token()
    address.access_token = make_token()
    server = RemoteServer(id="SRV1", description="Server 1", remote=Remote(remotes, address))

    rebuilt = RemoteServer.deserialize(server.serialize())

    assert rebuilt.address.access_token == address.access_token
    assert rebuilt.address.refresh_token == ""
    assert rebuilt.address.password == ""


@pytest.mark.unit
def test_remote_server_deserialize(address):
    data = {"id_on_remote": "SRV1", "description": "Server 1", "address": address.to_dict()}

    server = RemoteServer.deserialize(data)

    assert server.id_on_remote == "SRV1"
    assert server.description == "Server 1"
    assert server.address.url == address.url
    assert server.address.port == address.port
    assert server.address.username == address.username


@pytest.mark.unit
def test_remote_server_deserialize_builds_a_remote_with_no_remotes_collection():
    """Only used for the execution round-trip (see Query.serialize()) - the reconstructed
    Remote is hollow (Remote(None, address)), so save()/delete() must raise on it, even
    though nothing on this round-trip ever calls them."""
    data = {
        "id_on_remote": "SRV1",
        "description": "Server 1",
        "address": RemoteAddress.from_dict({"url": "http://a", "port": 8000, "username": "alice"}).to_dict(),
    }

    server = RemoteServer.deserialize(data)

    assert server.remote.remotes is None
    with pytest.raises(RuntimeError):
        server.remote.save()


@pytest.mark.unit
def test_remote_server_serialize_deserialize_round_trip(address, remotes):
    remote = Remote(remotes, address)
    original = RemoteServer(id="SRV1", description="Server 1", remote=remote)

    rebuilt = RemoteServer.deserialize(original.serialize())

    assert rebuilt.id_on_remote == original.id_on_remote
    assert rebuilt.description == original.description
    assert rebuilt.address.url == original.address.url
    assert rebuilt.address.port == original.address.port
    assert rebuilt.address.username == original.address.username


@pytest.mark.unit
def test_remote_server_serialize_carries_user_infos(address, remotes):
    remote = Remote(remotes, address)
    remote.user_infos = {"username": "alice", "attribs_cust": {"dept": "IT"}}
    original = RemoteServer(id="SRV1", description="Server 1", remote=remote)

    data = original.serialize()
    rebuilt = RemoteServer.deserialize(data)

    assert data["user_infos"] == remote.user_infos
    assert rebuilt.remote.user_infos == remote.user_infos


@pytest.mark.unit
def test_remote_server_deserialize_without_user_infos_defaults_to_none(address):
    data = {"id_on_remote": "SRV1", "description": "Server 1", "address": address.to_dict()}

    assert RemoteServer.deserialize(data).remote.user_infos is None


# ================================================================================
# Plain HTTP refused by the remote
# ================================================================================


@pytest.mark.unit
def test_refresh_servers_keeps_its_list_without_raising_when_the_remote_requires_https(address, remotes, monkeypatch):
    address.access_token = make_token()
    monkeypatch.setattr(httpx2, "get", refused_over_plain_http)
    remote = Remote(remotes, address)
    remote.servers = [RemoteServer(id="old", description="Old", remote=remote)]

    remote.refresh_servers()

    assert [s.id_on_remote for s in remote.servers] == ["old"]
    assert isinstance(remote.last_error, RemoteInsecureChannelError)


@pytest.mark.unit
def test_get_serialized_queries_keeps_its_list_without_raising_when_the_remote_requires_https(
    remote_server, monkeypatch
):
    remote_server.address.access_token = make_token()
    monkeypatch.setattr(httpx2, "get", refused_over_plain_http)
    remote_server.serialized_queries = [{"name": "old"}]

    result = remote_server.get_serialized_queries(DisplayFormat())

    assert result == [{"name": "old"}]
    assert isinstance(remote_server.last_error, RemoteInsecureChannelError)
