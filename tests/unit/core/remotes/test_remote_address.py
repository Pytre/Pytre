"""
Tests for Pytre_Core/remote_address.py
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import jwt
import pytest

from Pytre_Core.remote_address import LOCAL_SIGN_IN_URL, RemoteAddress, RemoteClock
from Pytre_Core.users import AuthType
from tests.unit.core.remotes.fakes import (
    date_header,
    make_expired_token,
    make_soon_to_expire_token,
    make_token,
    token_expiring_in,
)

# ================================================================================
# RemoteAddress
# ================================================================================


@pytest.mark.unit
def test_remote_address_from_dict_builds_valid_object():
    remote = RemoteAddress.from_dict({"url": "http://example.com", "port": 8000, "username": "alice"})

    assert remote.url == "http://example.com"
    assert remote.port == 8000
    assert remote.username == "alice"


@pytest.mark.unit
def test_remote_address_from_dict_coerces_string_port_to_int():
    remote = RemoteAddress.from_dict({"url": "http://example.com", "port": "8000", "username": "alice"})

    assert remote.port == 8000
    assert isinstance(remote.port, int)


@pytest.mark.unit
def test_remote_address_from_dict_rejects_non_dict():
    with pytest.raises(TypeError):
        RemoteAddress.from_dict("not_a_dict")  # type: ignore


@pytest.mark.unit
def test_remote_address_from_dict_rejects_missing_url():
    with pytest.raises(ValueError, match="required"):
        RemoteAddress.from_dict({"port": 8000})


@pytest.mark.unit
def test_remote_address_from_dict_rejects_missing_port():
    with pytest.raises(ValueError, match="required"):
        RemoteAddress.from_dict({"url": "http://example.com"})


@pytest.mark.unit
def test_remote_address_from_dict_rejects_empty_url():
    with pytest.raises(ValueError, match="empty"):
        RemoteAddress.from_dict({"url": "", "port": 8000})


@pytest.mark.unit
def test_remote_address_from_dict_rejects_non_numeric_port():
    with pytest.raises(ValueError, match="The port must be a whole number"):
        RemoteAddress.from_dict({"url": "http://example.com", "port": "not_a_number"})


@pytest.mark.unit
def test_remote_address_from_dict_rejects_missing_username():
    with pytest.raises(ValueError, match="required"):
        RemoteAddress.from_dict({"url": "http://example.com", "port": 8000})


@pytest.mark.unit
def test_remote_address_from_dict_rejects_empty_username():
    with pytest.raises(ValueError, match="empty"):
        RemoteAddress.from_dict({"url": "http://example.com", "port": 8000, "username": ""})


@pytest.mark.unit
def test_remote_address_to_dict_round_trips():
    original = {
        "uuid": "550e8400-e29b-41d4-a716-446655440000",
        "url": "http://example.com",
        "port": 8000,
        "username": "alice",
        "description": "Prod",
    }

    remote = RemoteAddress.from_dict(original)

    assert remote.to_dict() == original | {
        "encrypted_pwd": "",
        "token": "",
        "allow_unsecure_channel": False,
        "auth_method": "basic",
        "managed": False,
        "ask_for_login": True,
    }


@pytest.mark.unit
def test_remote_address_generates_uuid_when_not_given():
    remote = RemoteAddress(url="http://a", port=8000, username="alice")

    assert remote.uuid


@pytest.mark.unit
def test_remote_address_from_dict_generates_uuid_when_missing():
    remote = RemoteAddress.from_dict({"url": "http://a", "port": 8000, "username": "alice"})

    assert remote.uuid


@pytest.mark.unit
def test_remote_address_from_dict_preserves_given_uuid():
    """Regression: save()/load() rely on the uuid surviving a to_dict()/from_dict() round
    trip unchanged - a missing or regenerated uuid breaks identity across a reload."""
    remote = RemoteAddress.from_dict(
        {
            "uuid": "550e8400-e29b-41d4-a716-446655440000",
            "url": "http://a",
            "port": 8000,
            "username": "alice",
        }
    )

    assert remote.uuid == "550e8400-e29b-41d4-a716-446655440000"


@pytest.mark.unit
def test_remote_address_from_dict_leaves_description_unset_when_missing():
    """No default is synthesized and persisted at load time - a stale "url:port" baked in
    at creation wouldn't track later address edits. description_for_ui() computes the
    fallback dynamically instead (see test_description_for_ui_falls_back_to_id below)."""
    remote = RemoteAddress.from_dict({"url": "http://example.com", "port": 8000, "username": "alice"})

    assert not remote.description


@pytest.mark.unit
def test_description_for_ui_falls_back_to_id_when_description_is_empty():
    remote = RemoteAddress(url="http://example.com", port=8000, username="alice")

    assert remote.description_for_ui == remote.id


@pytest.mark.unit
def test_description_for_ui_returns_description_when_set():
    remote = RemoteAddress(url="http://example.com", port=8000, username="alice", description="Prod")

    assert remote.description_for_ui == "Prod"


@pytest.mark.unit
def test_remote_address_from_dict_keeps_provided_description():
    remote = RemoteAddress.from_dict(
        {
            "url": "http://example.com",
            "port": 8000,
            "username": "alice",
            "description": "Prod",
        }
    )

    assert remote.description == "Prod"


@pytest.mark.unit
def test_remote_address_allow_unsecure_channel_defaults_to_false():
    remote = RemoteAddress(url="http://a", port=8000, username="alice")

    assert remote.allow_unsecure_channel is False


@pytest.mark.unit
def test_remote_address_from_dict_defaults_allow_unsecure_channel_to_false():
    remote = RemoteAddress.from_dict({"url": "http://a", "port": 8000, "username": "alice"})

    assert remote.allow_unsecure_channel is False


@pytest.mark.unit
@pytest.mark.parametrize("value", [True, False])
def test_remote_address_from_dict_accepts_native_bool_allow_unsecure_channel(value):
    """The value read from Pytre_Remotes.json (via json.load()) is already a real bool -
    must be preserved as-is, not just treated as truthy/falsy."""
    remote = RemoteAddress.from_dict(
        {
            "url": "http://a",
            "port": 8000,
            "username": "alice",
            "allow_unsecure_channel": value,
        }
    )

    assert remote.allow_unsecure_channel is value


@pytest.mark.unit
@pytest.mark.parametrize(
    "value, expected",
    [("true", True), ("True", True), ("TRUE", True), ("false", False), ("False", False), ("0", False), ("1", False)],
)
def test_remote_address_from_dict_parses_string_allow_unsecure_channel_case_insensitively(value, expected):
    """Regression: a csv-imported value is always a string - a naive truthy check would treat
    the string "false" (or "0") as truthy, same class of bug already hit with
    ServerField.TRUST_CERTIFICATE - only the case-insensitive text "true" must parse as True."""
    remote = RemoteAddress.from_dict(
        {
            "url": "http://a",
            "port": 8000,
            "username": "alice",
            "allow_unsecure_channel": value,
        }
    )

    assert remote.allow_unsecure_channel is expected


@pytest.mark.unit
def test_remote_address_to_dict_includes_allow_unsecure_channel():
    remote = RemoteAddress(url="http://a", port=8000, username="alice", allow_unsecure_channel=True)

    assert remote.to_dict()["allow_unsecure_channel"] is True


@pytest.mark.unit
def test_remote_address_auth_method_defaults_to_basic():
    remote = RemoteAddress(url="http://a", port=8000, username="alice")

    assert remote.auth_method is AuthType.BASIC


@pytest.mark.unit
def test_remote_address_from_dict_defaults_auth_method_to_basic_when_missing():
    """An existing Pytre_Remotes.json predating this field has no auth_method key at all -
    must behave exactly as before (password login), not raise or silently break."""
    remote = RemoteAddress.from_dict({"url": "http://a", "port": 8000, "username": "alice"})

    assert remote.auth_method is AuthType.BASIC


@pytest.mark.unit
@pytest.mark.parametrize("value", ["basic", "BASIC", "oidc", "OIDC"])
def test_remote_address_from_dict_parses_auth_method_case_insensitively(value):
    remote = RemoteAddress.from_dict({"url": "http://a", "port": 8000, "username": "alice", "auth_method": value})

    assert remote.auth_method is AuthType.from_value(value)


@pytest.mark.unit
@pytest.mark.parametrize("value", ["none", "NONE", "not-a-real-auth-method", ""])
def test_remote_address_from_dict_falls_back_to_basic_for_none_or_invalid_auth_method(value):
    """AuthType.NONE has no meaning for a remote (there's no way to log in without a method) -
    treated the same as any other invalid/unrecognized value, falls back to AuthType.BASIC."""
    remote = RemoteAddress.from_dict({"url": "http://a", "port": 8000, "username": "alice", "auth_method": value})

    assert remote.auth_method is AuthType.BASIC


@pytest.mark.unit
def test_remote_address_to_dict_includes_auth_method():
    remote = RemoteAddress(url="http://a", port=8000, username="alice", auth_method=AuthType.OIDC)

    assert remote.to_dict()["auth_method"] == "oidc"


@pytest.mark.unit
def test_remote_address_from_dict_auth_method_round_trips():
    original = RemoteAddress(url="http://a", port=8000, username="alice", auth_method=AuthType.OIDC)

    rebuilt = RemoteAddress.from_dict(original.to_dict())

    assert rebuilt.auth_method is AuthType.OIDC


@pytest.mark.unit
@pytest.mark.parametrize(
    "url, expected",
    [
        ("http://localhost", True),
        ("http://127.0.0.1", True),
        ("http://127.0.1.5", True),
        ("http://[::1]", True),
        ("https://localhost", True),
        ("http://192.168.1.20", False),
        ("https://pytre.example.com", False),
        ("http://localhost.example.com", False),
    ],
)
def test_is_this_machine(url, expected):
    assert RemoteAddress(url=url, port=8000, username="alice").is_this_machine is expected


@pytest.mark.unit
@pytest.mark.parametrize("url", ["http://127.0.0.1", "HTTP://127.0.0.1/"])
def test_remote_address_from_dict_keeps_the_address_of_a_local_remote_quietly(url, caplog):
    with caplog.at_level(logging.WARNING):
        remote = RemoteAddress.from_dict({"url": url, "port": 8000, "username": "alice", "auth_method": "local"})

    assert remote.auth_method is AuthType.LOCAL
    assert remote.url == LOCAL_SIGN_IN_URL
    assert caplog.records == []


@pytest.mark.unit
@pytest.mark.parametrize("url", ["http://localhost", "https://pytre.example.com", "http://192.168.1.20"])
def test_remote_address_from_dict_signs_a_local_remote_in_to_this_machine(url, caplog):
    """The local sign-in channel only reaches the server of this machine: any other address given, e.g. the server's
    one written in a deployed file out of habit, is ignored and logged, its tokens are never sent elsewhere"""
    remote_dict = {"url": url, "port": 8000, "username": "alice", "auth_method": "local"}
    remote_dict["allow_unsecure_channel"] = "true"

    with caplog.at_level(logging.WARNING):
        remote = RemoteAddress.from_dict(remote_dict)

    assert remote.auth_method is AuthType.LOCAL
    assert remote.url == LOCAL_SIGN_IN_URL
    assert remote.allow_unsecure_channel is False
    assert [record.getMessage() for record in caplog.records] == [
        f"Local remote on port 8000: URL {url!r} ignored, {LOCAL_SIGN_IN_URL} used"
    ]


@pytest.mark.unit
def test_remote_address_from_dict_keeps_the_address_of_a_remote_that_isnt_local():
    remote_dict = {"url": "https://pytre.example.com", "port": 8000, "username": "alice", "auth_method": "basic"}
    remote_dict["allow_unsecure_channel"] = "true"

    remote = RemoteAddress.from_dict(remote_dict)

    assert remote.url == "https://pytre.example.com"
    assert remote.allow_unsecure_channel is True


@pytest.mark.unit
def test_remote_address_id_is_built_from_username_url_and_port():
    remote = RemoteAddress(url="HTTP://Example.COM", port=8000, username="Alice")

    assert remote.id == "alice@http://example.com:8000"
    assert remote.id == remote.id  # stable across repeated access


@pytest.mark.unit
@pytest.mark.parametrize(
    "url, port, username",
    [("", 8000, "alice"), ("http://a", "", "alice"), ("http://a", 8000, ""), ("http://a", 8000, "  ")],
)
def test_remote_address_id_raises_if_any_value_blank(url, port, username):
    with pytest.raises(ValueError):
        _ = RemoteAddress(url=url, port=port, username=username).id


@pytest.mark.unit
def test_remote_address_tokens_default_to_empty():
    remote = RemoteAddress(url="http://a", port=8000, username="alice")

    assert remote.access_token == ""
    assert remote.refresh_token == ""


@pytest.mark.unit
def test_remote_address_access_token_is_excluded_from_to_dict():
    """access_token is in-memory only, deliberately never persisted to Pytre_Remotes.json -
    only the refresh_token (as encrypted "token") is."""
    remote = RemoteAddress(url="http://a", port=8000, username="alice")
    remote.access_token = "some-access-token"

    assert "access_token" not in remote.to_dict()


@pytest.mark.unit
def test_remote_address_to_dict_encrypts_refresh_token():
    remote = RemoteAddress(url="http://a", port=8000, username="alice")
    remote.refresh_token = "some-refresh-token"

    assert remote.to_dict()["token"] != "some-refresh-token"
    assert remote.to_dict()["token"] != ""


@pytest.mark.unit
def test_remote_address_from_dict_never_sets_access_token():
    remote = RemoteAddress.from_dict({"url": "http://a", "port": 8000, "username": "alice"})

    assert remote.access_token == ""


@pytest.mark.unit
def test_remote_address_from_dict_decrypts_refresh_token_round_trip():
    original = RemoteAddress(url="http://a", port=8000, username="alice")
    original.refresh_token = "some-refresh-token"

    rebuilt = RemoteAddress.from_dict(original.to_dict())

    assert rebuilt.refresh_token == "some-refresh-token"


# ================================================================================
# RemoteAddress.refresh_token_is_valid / access_token_is_valid
# ================================================================================


@pytest.mark.unit
def test_refresh_token_is_valid_false_when_empty():
    remote = RemoteAddress(url="http://a", port=8000, username="alice")

    assert remote.refresh_token_is_valid() is False


@pytest.mark.unit
def test_refresh_token_is_valid_false_when_malformed():
    remote = RemoteAddress(url="http://a", port=8000, username="alice")
    remote.refresh_token = "not-a-real-token"

    assert remote.refresh_token_is_valid() is False


@pytest.mark.unit
def test_refresh_token_is_valid_true_for_a_well_formed_unexpired_token():
    remote = RemoteAddress(url="http://a", port=8000, username="alice")
    remote.refresh_token = make_token()

    assert remote.refresh_token_is_valid() is True


@pytest.mark.unit
def test_refresh_token_is_valid_false_when_expired():
    """Regression: jwt.decode(token, options={"verify_signature": False}) silently disables
    PyJWT's own expiry check too - a token past its exp claim used to be reported as valid.
    _token_is_valid() compares exp itself, by the server's clock."""
    remote = RemoteAddress(url="http://a", port=8000, username="alice")
    remote.refresh_token = make_expired_token()

    assert remote.refresh_token_is_valid() is False


@pytest.mark.unit
def test_refresh_token_is_valid_false_when_expiring_within_margin():
    """A token that hasn't technically hit its exp claim yet, but expires soon enough that it
    might not survive the round trip to the server, must still be treated as unusable - not
    just tokens that are already fully expired."""
    remote = RemoteAddress(url="http://a", port=8000, username="alice")
    remote.refresh_token = make_soon_to_expire_token()

    assert remote.refresh_token_is_valid() is False


@pytest.mark.unit
def test_access_token_is_valid_false_when_empty():
    remote = RemoteAddress(url="http://a", port=8000, username="alice")

    assert remote.access_token_is_valid() is False


@pytest.mark.unit
def test_access_token_is_valid_true_for_a_well_formed_unexpired_token():
    remote = RemoteAddress(url="http://a", port=8000, username="alice")
    remote.access_token = make_token()

    assert remote.access_token_is_valid() is True


@pytest.mark.unit
def test_access_token_is_valid_false_when_expired():
    remote = RemoteAddress(url="http://a", port=8000, username="alice")
    remote.access_token = make_expired_token()

    assert remote.access_token_is_valid() is False


@pytest.mark.unit
def test_access_token_is_valid_false_when_expiring_within_margin():
    remote = RemoteAddress(url="http://a", port=8000, username="alice")
    remote.access_token = make_soon_to_expire_token()

    assert remote.access_token_is_valid() is False


@pytest.mark.unit
@pytest.mark.parametrize(
    "claims", [{"sub": "alice"}, {"sub": "alice", "exp": "tomorrow"}], ids=["none", "not-a-number"]
)
def test_token_without_a_numeric_exp_is_not_valid(claims):
    remote = RemoteAddress(url="http://a", port=8000, username="alice")
    remote.access_token = jwt.encode(claims, "test-secret-at-least-32-bytes-long", algorithm="HS256")

    assert remote.access_token_is_valid() is False


# ================================================================================
# RemoteClock: the tokens judged by the server's clock
# ================================================================================


def _answer(server_ahead: timedelta | None = None, date: str | None = None) -> httpx2.Response:
    """An answer of a server whose clock is `server_ahead` of this computer's, or with `date` as Date header, or
    without any"""
    headers = date_header(server_ahead) if server_ahead is not None else {}
    if date is not None:
        headers = {"date": date}
    return httpx2.Response(200, headers=headers)


def _close_to(offset: timedelta | None, expected: timedelta) -> bool:
    """Whether `offset` is `expected`, give or take the second of the Date header and the time of the test"""
    return offset is not None and abs(offset - expected) < timedelta(seconds=2)


@pytest.mark.unit
@pytest.mark.parametrize("server_ahead", [timedelta(hours=1), timedelta(hours=-1), timedelta(0)])
def test_clock_offset_in_reads_how_far_ahead_the_server_is(server_ahead):
    assert _close_to(RemoteClock.offset_in(_answer(server_ahead)), server_ahead)


@pytest.mark.unit
@pytest.mark.parametrize(
    "date",
    [None, "", "not a date", "Sun, 06 Dec 2026 16:18:33 -0000"],
    ids=["missing", "empty", "unreadable", "no-tz"],
)
def test_clock_offset_in_is_none_without_a_readable_date(date):
    assert RemoteClock.offset_in(_answer(date=date)) is None


@pytest.mark.unit
def test_clock_now_is_this_computer_s_until_an_offset_is_known():
    clock = RemoteClock()

    assert clock.offset is None
    assert abs(clock.now() - datetime.now(UTC)) < timedelta(seconds=1)


@pytest.mark.unit
def test_clock_now_is_the_server_s_once_noted():
    clock = RemoteClock()

    clock.note(_answer(timedelta(hours=1)), "srv:8000")

    assert abs(clock.now() - (datetime.now(UTC) + timedelta(hours=1))) < timedelta(seconds=2)


@pytest.mark.unit
def test_clock_keeps_the_last_offset_when_an_answer_has_no_date():
    """e.g. a proxy removing the header: the clock doesn't fall back to this computer's"""
    clock = RemoteClock()
    clock.note(_answer(timedelta(hours=1)), "srv:8000")

    clock.note(_answer(), "srv:8000")

    assert _close_to(clock.offset, timedelta(hours=1))


@pytest.mark.unit
def test_clock_logs_a_wide_offset_when_it_appears(caplog):
    """Once while it stays wide, again if it comes back after the clock was set right: a computer whose clock drifts
    (e.g. a virtual machine after its host slept) is reported each time"""
    clock = RemoteClock()

    with caplog.at_level(logging.WARNING):
        for server_ahead in (timedelta(0), timedelta(hours=1), timedelta(hours=1), timedelta(0), timedelta(hours=-1)):
            clock.note(_answer(server_ahead), "srv:8000")

    messages = [record.getMessage() for record in caplog.records]
    assert len(messages) == 2
    assert "60 min behind the one of srv:8000" in messages[0]
    assert "60 min ahead of the one of srv:8000" in messages[1]


@pytest.mark.unit
def test_clock_doesnt_log_a_small_offset(caplog):
    with caplog.at_level(logging.WARNING):
        RemoteClock().note(_answer(timedelta(minutes=1)), "srv:8000")

    assert caplog.records == []


@pytest.mark.unit
def test_token_expired_for_the_server_is_not_valid_on_a_computer_behind():
    """The case of a computer an hour behind: its clock alone takes a token expired for the server as valid, the
    execution then refused with a 401 it can't recover from"""
    remote = RemoteAddress(url="http://a", port=8000, username="alice")
    remote.access_token = token_expiring_in(timedelta(minutes=20))  # by this computer's clock
    assert remote.access_token_is_valid() is True

    remote.clock.note(_answer(timedelta(hours=1)), remote.base_id)

    assert remote.access_token_is_valid() is False


@pytest.mark.unit
def test_token_still_valid_for_the_server_is_valid_on_a_computer_ahead():
    remote = RemoteAddress(url="http://a", port=8000, username="alice")
    remote.access_token = token_expiring_in(timedelta(minutes=-20))  # by this computer's clock
    assert remote.access_token_is_valid() is False

    remote.clock.note(_answer(timedelta(hours=-1)), remote.base_id)

    assert remote.access_token_is_valid() is True


@pytest.mark.unit
def test_clock_is_kept_in_memory_only():
    remote = RemoteAddress(url="http://a", port=8000, username="alice")
    remote.clock.note(_answer(timedelta(hours=1)), remote.base_id)

    assert RemoteAddress.from_dict(remote.to_dict()).clock.offset is None


# ================================================================================
# Plain HTTP and the enterprise policy (plain_http_remotes)
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(
    ("url", "allow_unsecure", "plain_http_allowed", "expected"),
    [
        ("https://srv.example.com", False, False, True),
        ("http://127.0.0.1", False, False, True),
        ("http://127.1.2.3", False, False, True),
        ("http://localhost", False, False, True),
        ("http://[::1]", False, False, True),
        ("http://10.0.0.5", False, True, True),
        ("http://10.0.0.5", False, False, False),
        ("http://192.168.1.10", True, False, False),
        ("http://srv.example.com", True, True, True),
        ("http://srv.example.com", True, False, False),
        ("http://srv.example.com", False, True, False),
        ("http://8.8.8.8", False, True, False),
    ],
    ids=[
        "https",
        "loopback",
        "loopback-range",
        "localhost",
        "ipv6-loopback",
        "private-allowed",
        "private-disabled",
        "private-ticked-disabled",
        "host-ticked-allowed",
        "host-ticked-disabled",
        "host-unticked-allowed",
        "public-allowed",
    ],
)
def test_channel_is_allowed(url, allow_unsecure, plain_http_allowed, expected):
    address = RemoteAddress(url=url, port=8000, username="alice", allow_unsecure_channel=allow_unsecure)

    assert address.channel_is_allowed(plain_http_allowed) is expected


# ================================================================================
# Remotes deployed by the administrator
# ================================================================================


@pytest.mark.unit
def test_remote_address_from_a_former_file_is_not_managed_and_asks_for_login():
    address = RemoteAddress.from_dict({"url": "http://a", "port": 8000, "username": "alice"})

    assert address.managed is False
    assert address.ask_for_login is True


@pytest.mark.unit
def test_remote_address_managed_and_ask_for_login_round_trip():
    address = RemoteAddress(url="http://a", port=8000, username="alice", managed=True, ask_for_login=False)

    rebuilt = RemoteAddress.from_dict(address.to_dict())

    assert rebuilt.managed is True
    assert rebuilt.ask_for_login is False


@pytest.mark.unit
def test_remote_address_base_id_ignores_case_and_a_trailing_slash():
    address = RemoteAddress(url="https://A.example.com/", port=443, username="Alice")

    assert address.base_id == "https://a.example.com:443"
    assert address.id == "alice@https://a.example.com:443"


# ================================================================================
# Remote.login() one thread at a time, Remote.ensure_session()
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize("which", ["refresh", "access"])
def test_token_is_valid_for_a_given_time(address, which):
    setattr(address, f"{which}_token", token_expiring_in(timedelta(hours=1)))
    is_valid = getattr(address, f"{which}_token_is_valid")

    assert is_valid(timedelta(minutes=50)) is True
    assert is_valid(timedelta(hours=2)) is False


# ================================================================================
# Refresh token shared by the instances of the client, under the lock of the remotes file
# ================================================================================


def _same_account_as(address: RemoteAddress, **changes: Any) -> RemoteAddress:
    """The address of `address`'s account, as another instance of the client would have written it, with `changes`"""
    fields: dict[str, Any] = {"url": address.url, "port": address.port, "username": address.username}
    fields["uuid"] = address.uuid
    return RemoteAddress(**fields | changes)


@pytest.mark.unit
@pytest.mark.parametrize(
    "own, seen, stored, kept",
    [
        pytest.param("T1", "T1", "T1", "T1", id="unchanged"),
        pytest.param("T2", "T1", "T1", "T2", id="got by this instance, not written yet"),
        pytest.param("T2", "T2", "T3", "T3", id="renewed by another instance"),
        pytest.param("T2", "T1", "T3", "T2", id="both got one: its own is unused"),
        pytest.param("", "T1", "T1", "T1", id="emptied after a failure"),
    ],
)
def test_adopt_stored_refresh_token(address, own, seen, stored, kept):
    """`seen` is the token this instance last read from or wrote to the remotes file"""
    address.refresh_token = seen
    address.remember_stored_refresh_token()
    address.refresh_token = own
    stored_address = _same_account_as(address, refresh_token=stored)

    taken = address.adopt_stored_refresh_token(stored_address)

    assert address.refresh_token == kept
    assert taken is (kept != own)


@pytest.mark.unit
@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"url": "http://127.0.0.2"}, id="url"),
        pytest.param({"port": 8001}, id="port"),
        pytest.param({"username": "bob"}, id="username"),
        pytest.param({"auth_method": AuthType.OIDC}, id="auth method"),
    ],
)
def test_adopt_stored_refresh_token_never_takes_the_token_of_another_account(address, change):
    address.refresh_token = "T1"
    address.remember_stored_refresh_token()
    stored_address = _same_account_as(address, refresh_token="T2", **change)

    assert address.adopt_stored_refresh_token(stored_address) is False
    assert address.refresh_token == "T1"
