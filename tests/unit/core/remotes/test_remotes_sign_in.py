"""
Tests for Pytre_Core/remotes.py: health check, sign-in by password and SSO, channel allowed, session kept
"""

import threading
import time
from datetime import timedelta

import httpx2
import pytest

from Pytre_Core import remotes as remotes_module
from Pytre_Core.i18n import translated_msg
from Pytre_Core.local_channel_protocol import LocalChannelUnavailableError, LocalSignInRefusedError, SessionTokens
from Pytre_Core.policy import PlainHttpRemotesPolicy
from Pytre_Core.remote_address import REMOTES_CIPHER, RemoteAddress
from Pytre_Core.remote_http import (
    RemoteAuthError,
    RemoteError,
    RemoteHTTPStatusError,
    RemoteInsecureChannelError,
    RemoteLocalSignInError,
    RemoteRequestError,
    RemoteSsoRequiredError,
)
from Pytre_Core.remotes import Remote
from Pytre_Core.users import AuthType
from tests.unit.core.remotes.fakes import (
    FakeResponse,
    date_header,
    http_answer,
    make_expired_token,
    make_token,
    read_remotes_file,
    refused_over_plain_http,
    status_error,
    token_expiring_in,
)

REAL_PLAIN_HTTP_ALLOWED = remotes_module.plain_http_allowed  # kept before the fixture below replaces it


# ================================================================================
# Remote.check_health
# ================================================================================


@pytest.mark.unit
def test_check_health_returns_true_on_success(address, remotes, monkeypatch):
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse({"status": "ok"}))

    result = Remote(remotes, address).check_health()

    assert result is True


@pytest.mark.unit
def test_check_health_sends_correct_url(address, remotes, monkeypatch):
    captured = {}

    def fake_get(url, timeout=None):
        captured["url"] = url
        return FakeResponse({"status": "ok"})

    monkeypatch.setattr(httpx2, "get", fake_get)

    Remote(remotes, address).check_health()

    assert captured["url"] == "http://127.0.0.1:8000/health"


@pytest.mark.unit
def test_check_health_success_clears_last_error(address, remotes, monkeypatch):
    remote = Remote(remotes, address)
    remote.last_error = RemoteError("previous failure")
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse({"status": "ok"}))

    remote.check_health()

    assert remote.last_error is None


@pytest.mark.unit
def test_check_health_raises_remote_request_error_on_connection_failure(address, remotes, monkeypatch):
    def fake_get(**kwargs):
        raise httpx2.ConnectError("boom")

    monkeypatch.setattr(httpx2, "get", fake_get)

    remote = Remote(remotes, address)
    with pytest.raises(RemoteRequestError):
        remote.check_health()

    assert isinstance(remote.last_error, RemoteRequestError)


@pytest.mark.unit
def test_check_health_raises_remote_http_status_error_with_detail(address, remotes, monkeypatch):
    error = status_error(503, {"detail": "Server is shutting down"})
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse(status_error=error))

    remote = Remote(remotes, address)
    with pytest.raises(RemoteHTTPStatusError, match="Server is shutting down"):
        remote.check_health()

    assert isinstance(remote.last_error, RemoteHTTPStatusError)


# ================================================================================
# Remote.login
# ================================================================================


@pytest.mark.unit
def test_login_success_stores_both_tokens(address, remotes, monkeypatch):
    """No refresh_token stored yet, so login() must go straight to a full /login and store
    both the new refresh_token and access_token it returns."""
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: FakeResponse({"refresh_token": "r1", "access_token": "a1"}))

    result = Remote(remotes, address).login()

    assert result is True
    assert address.refresh_token == "r1"
    assert address.access_token == "a1"


@pytest.mark.unit
def test_login_sends_url_username_and_password(address, remotes, monkeypatch):
    address.password = "s3cret"
    captured = {}

    def fake_post(url, json, timeout):
        captured["url"] = url
        captured["json"] = json
        return FakeResponse({"refresh_token": "r1", "access_token": "a1"})

    monkeypatch.setattr(httpx2, "post", fake_post)

    Remote(remotes, address).login()

    assert captured["url"] == "http://127.0.0.1:8000/login"
    assert captured["json"] == {"username": "alice", "password": "s3cret"}


@pytest.mark.unit
def test_login_uses_valid_refresh_token_and_skips_full_login(address, remotes, monkeypatch):
    """The cheap path: a still-valid refresh_token gets a fresh access_token via /refresh,
    without ever sending the username/password again."""
    address.refresh_token = make_token()
    captured = {}

    def fake_post(url, json, timeout):
        captured["url"] = url
        captured["json"] = json
        return FakeResponse({"access_token": "new-access"})

    monkeypatch.setattr(httpx2, "post", fake_post)

    result = Remote(remotes, address).login()

    assert result is True
    assert captured["url"] == "http://127.0.0.1:8000/refresh"
    assert captured["json"] == {"refresh_token": address.refresh_token}
    assert address.access_token == "new-access"


@pytest.mark.unit
def test_login_via_refresh_persists_a_new_refresh_token_when_the_server_sends_one(address, remotes, monkeypatch):
    """Lot 7: an OIDC account just reconfirmed active at the IdP gets a fresh, longer-lived Pytre
    refresh token back from /refresh - persisted immediately, or it would only live in memory for
    this session and be lost on the next Pytre_Client restart."""
    address.refresh_token = make_token()
    monkeypatch.setattr(
        httpx2, "post", lambda **kwargs: FakeResponse({"access_token": "new-access", "refresh_token": "rotated-rt"})
    )

    result = Remote(remotes, address).login()

    assert result is True
    assert address.refresh_token == "rotated-rt"
    saved = read_remotes_file(remotes.remotes_file)
    assert REMOTES_CIPHER.decrypt(saved[address.uuid]["token"]) == "rotated-rt"


@pytest.mark.unit
def test_login_via_refresh_does_not_persist_when_the_server_omits_a_new_refresh_token(address, remotes, monkeypatch):
    """The common case (most /refresh calls don't reverify against the IdP, and a BASIC account
    never gets a rolled refresh token at all) must behave exactly as before Lot 7 - nothing written
    to disk just because /refresh was called."""
    address.refresh_token = make_token()
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: FakeResponse({"access_token": "new-access"}))

    result = Remote(remotes, address).login()

    assert result is True
    assert not remotes.remotes_file.exists()  # save() never called, nothing persisted


@pytest.mark.unit
def test_login_via_refresh_does_not_raise_for_a_standalone_remote_without_a_remotes_collection(address, monkeypatch):
    """A Remote built only to carry an address (e.g. RemoteServer.deserialize(), used for the
    execution round-trip) has no Remotes collection to persist to - Remote.save() would raise
    RuntimeError there, so persistence must be skipped silently rather than attempted."""
    address.refresh_token = make_token()
    monkeypatch.setattr(
        httpx2, "post", lambda **kwargs: FakeResponse({"access_token": "new-access", "refresh_token": "rotated-rt"})
    )

    result = Remote(None, address).login()  # must not raise

    assert result is True
    assert address.refresh_token == "rotated-rt"


@pytest.mark.unit
def test_login_via_full_login_persists_the_new_token_pair(address, remotes, monkeypatch):
    """The full username/password /login path now persists too, closing the same general gap -
    not OIDC-specific, but needed for the OIDC-specific rolling renewal above to actually survive
    a Pytre_Client restart."""
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: FakeResponse({"refresh_token": "r1", "access_token": "a1"}))

    result = Remote(remotes, address).login()

    assert result is True
    saved = read_remotes_file(remotes.remotes_file)
    assert REMOTES_CIPHER.decrypt(saved[address.uuid]["token"]) == "r1"


@pytest.mark.unit
def test_login_via_full_login_does_not_raise_for_a_standalone_remote_without_a_remotes_collection(
    address, monkeypatch
):
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: FakeResponse({"refresh_token": "r1", "access_token": "a1"}))

    result = Remote(None, address).login()  # must not raise

    assert result is True
    assert address.refresh_token == "r1"


@pytest.mark.unit
def test_login_skips_refresh_call_when_refresh_token_is_expired(address, remotes, monkeypatch):
    """Regression: an expired refresh_token used to be reported as valid (see
    test_refresh_token_is_valid_false_when_expired) - login() would then waste a POST /refresh
    round trip guaranteed to fail server-side before falling back to a full /login. It must
    now go straight to /login."""
    address.refresh_token = make_expired_token()
    address.password = "s3cret"
    captured = {}

    def fake_post(url, json, timeout):
        captured["url"] = url
        return FakeResponse({"refresh_token": "new-refresh", "access_token": "new-access"})

    monkeypatch.setattr(httpx2, "post", fake_post)

    result = Remote(remotes, address).login()

    assert result is True
    assert captured["url"] == "http://127.0.0.1:8000/login"  # never called /refresh


@pytest.mark.unit
def test_login_falls_back_to_full_login_when_refresh_request_fails(address, remotes, monkeypatch):
    """Regression: a valid-looking but server-rejected refresh_token must fall through to a
    full username/password /login, not give up immediately (an early `return False` here was
    a real bug found in review - it skipped this fallback entirely)."""
    address.refresh_token = make_token()
    address.password = "s3cret"

    def fake_post(url, json, timeout):
        if url.endswith("/refresh"):
            raise httpx2.ConnectError("boom")
        return FakeResponse({"refresh_token": "new-refresh", "access_token": "new-access"})

    monkeypatch.setattr(httpx2, "post", fake_post)

    result = Remote(remotes, address).login()

    assert result is True
    assert address.refresh_token == "new-refresh"
    assert address.access_token == "new-access"


@pytest.mark.unit
def test_login_raises_remote_request_error_and_clears_tokens_on_request_error(address, remotes, monkeypatch):
    address.access_token = "stale-access-token"

    def fake_post(**kwargs):
        raise httpx2.ConnectError("boom")

    monkeypatch.setattr(httpx2, "post", fake_post)

    remote = Remote(remotes, address)
    with pytest.raises(RemoteRequestError):
        remote.login()

    assert address.access_token == ""
    assert address.refresh_token == ""
    assert isinstance(remote.last_error, RemoteRequestError)


@pytest.mark.unit
def test_login_on_a_connection_error_shows_its_own_text_not_the_systems(address, remotes, monkeypatch):
    """The text of an error of the system is in the language of the system: the client shows its own instead, and
    logs the type and code of the system's error"""
    system_text = "Aucune connexion n'a pu être établie car l'ordinateur cible l'a expressément refusée"

    def fake_post(**kwargs):
        raise httpx2.ConnectError(system_text) from ConnectionRefusedError(111, system_text)

    monkeypatch.setattr(httpx2, "post", fake_post)

    remote = Remote(remotes, address)
    with pytest.raises(RemoteRequestError):
        remote.login()

    assert remote.last_error is not None
    shown = translated_msg(remote.last_error)
    assert system_text not in shown
    assert shown.endswith("failed: connection refused, the server may not be running")
    assert str(remote.last_error).endswith("(ConnectionRefusedError 111)")


@pytest.mark.unit
def test_login_raises_remote_auth_error_and_clears_tokens_on_http_status_error(address, remotes, monkeypatch):
    """A HTTPStatusError on /login is always a credentials problem - the API has no other
    reason to reject a login attempt with a non-2xx status."""
    address.access_token = "stale-access-token"
    error = status_error(401)
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: FakeResponse(status_error=error))

    remote = Remote(remotes, address)
    with pytest.raises(RemoteAuthError):
        remote.login()

    assert address.access_token == ""
    assert address.refresh_token == ""
    assert isinstance(remote.last_error, RemoteAuthError)


@pytest.mark.unit
def test_login_refuses_plain_http_to_a_non_local_remote(address, remotes, monkeypatch):
    """Regression: sending the password over plain HTTP to a real, non-local host would
    expose it in cleartext on the network - login() must refuse before ever attempting the
    request, not just log a warning after the fact."""
    address.url = "http://example.com"

    def fake_post(**kwargs):
        pytest.fail("httpx2.post should not be called")

    monkeypatch.setattr(httpx2, "post", fake_post)

    remote = Remote(remotes, address)
    with pytest.raises(RemoteInsecureChannelError):
        remote.login()

    assert isinstance(remote.last_error, RemoteInsecureChannelError)


@pytest.mark.unit
def test_login_allows_https_to_a_non_local_remote(address, remotes, monkeypatch):
    address.url = "https://example.com"
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: FakeResponse({"refresh_token": "r1", "access_token": "a1"}))

    result = Remote(remotes, address).login()

    assert result is True
    assert address.refresh_token == "r1"
    assert address.access_token == "a1"


@pytest.mark.unit
def test_login_allows_plain_http_to_localhost(address, remotes, monkeypatch):
    address.url = "http://localhost"
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: FakeResponse({"refresh_token": "r1", "access_token": "a1"}))

    result = Remote(remotes, address).login()

    assert result is True


@pytest.mark.unit
def test_login_allows_plain_http_to_a_private_network_address(address, remotes, monkeypatch):
    """Not just localhost/127.0.0.1 - any RFC 1918 private-network address is exempt, since
    Pytre_Server is expected to run on an internal network, not just on the same machine."""
    address.url = "http://192.168.1.10"
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: FakeResponse({"refresh_token": "r1", "access_token": "a1"}))

    result = Remote(remotes, address).login()

    assert result is True


@pytest.mark.unit
def test_login_refuses_plain_http_to_a_public_ip(address, remotes, monkeypatch):
    address.url = "http://8.8.8.8"

    def fake_post(**kwargs):
        pytest.fail("httpx2.post should not be called")

    monkeypatch.setattr(httpx2, "post", fake_post)

    remote = Remote(remotes, address)
    with pytest.raises(RemoteInsecureChannelError):
        remote.login()


@pytest.mark.unit
def test_login_allows_plain_http_to_a_public_ip_when_allow_unsecure_channel_is_true(address, remotes, monkeypatch):
    """The explicit opt-out (e.g. an enterprise/Azure network not detected as private) lets a plain HTTP login
    through when the enterprise policy allows plain HTTP - login() proceeds normally."""
    address.url = "http://8.8.8.8"
    address.allow_unsecure_channel = True
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: FakeResponse({"refresh_token": "r1", "access_token": "a1"}))

    result = Remote(remotes, address).login()

    assert result is True


# ================================================================================
# Plain HTTP and the enterprise policy (plain_http_remotes)
# ================================================================================


@pytest.mark.unit
def test_check_channel_accepts_an_allowed_channel(address, remotes):
    remote = Remote(remotes, address)  # http://127.0.0.1

    remote.check_channel()

    assert remote.last_error is None


@pytest.mark.unit
def test_check_channel_refusal_names_the_organization_when_the_policy_disables_plain_http(
    address, remotes, monkeypatch
):
    monkeypatch.setattr("Pytre_Core.remotes.plain_http_allowed", lambda: False)
    address.url = "http://10.0.0.5"
    remote = Remote(remotes, address)

    expected = "disabled by your organization: its address must start with https://"
    with pytest.raises(RemoteInsecureChannelError, match=expected):
        remote.check_channel()

    assert isinstance(remote.last_error, RemoteInsecureChannelError)


@pytest.mark.unit
def test_check_channel_refusal_when_the_policy_allows_plain_http(address, remotes):
    address.url = "http://8.8.8.8"

    with pytest.raises(RemoteInsecureChannelError, match="isn't allowed over plain HTTP"):
        Remote(remotes, address).check_channel()


@pytest.mark.unit
def test_login_ignores_allow_unsecure_channel_when_the_policy_disables_plain_http(address, remotes, monkeypatch):
    """With plain_http_remotes disabled, neither a private address nor the user's opt-out lets credentials through."""
    monkeypatch.setattr("Pytre_Core.remotes.plain_http_allowed", lambda: False)
    address.url = "http://192.168.1.10"
    address.allow_unsecure_channel = True

    def fake_post(**kwargs):
        pytest.fail("httpx2.post should not be called")

    monkeypatch.setattr(httpx2, "post", fake_post)

    with pytest.raises(RemoteInsecureChannelError):
        Remote(remotes, address).login()


@pytest.mark.unit
def test_login_still_allows_plain_http_to_this_machine_when_the_policy_disables_it(address, remotes, monkeypatch):
    monkeypatch.setattr("Pytre_Core.remotes.plain_http_allowed", lambda: False)
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: FakeResponse({"refresh_token": "r1", "access_token": "a1"}))

    assert Remote(remotes, address).login() is True  # http://127.0.0.1


@pytest.mark.unit
@pytest.mark.parametrize(("policy", "expected"), [("ALLOWED", True), ("DISABLED", False)])
def test_plain_http_allowed_follows_the_policy(monkeypatch, policy, expected):
    monkeypatch.setattr(PlainHttpRemotesPolicy, "load", classmethod(lambda cls: PlainHttpRemotesPolicy[policy]))
    REAL_PLAIN_HTTP_ALLOWED.cache_clear()
    try:
        assert REAL_PLAIN_HTTP_ALLOWED() is expected
    finally:
        REAL_PLAIN_HTTP_ALLOWED.cache_clear()


@pytest.mark.unit
def test_plain_http_allowed_reads_the_policy_once(monkeypatch):
    """The policy file doesn't change while the app runs: reading it at each login would only flood the logs."""
    loads: list[int] = []

    def fake_load(cls):
        loads.append(1)
        return PlainHttpRemotesPolicy.ALLOWED

    monkeypatch.setattr(PlainHttpRemotesPolicy, "load", classmethod(fake_load))
    REAL_PLAIN_HTTP_ALLOWED.cache_clear()
    try:
        REAL_PLAIN_HTTP_ALLOWED()
        REAL_PLAIN_HTTP_ALLOWED()
    finally:
        REAL_PLAIN_HTTP_ALLOWED.cache_clear()

    assert len(loads) == 1


# ================================================================================
# Remote.login - SSO (AuthType.OIDC remotes have no password to fall back on)
# ================================================================================


@pytest.mark.unit
def test_login_raises_sso_required_for_an_oidc_remote_with_no_refresh_token(address, remotes, monkeypatch):
    address.auth_method = AuthType.OIDC

    def fake_post(**kwargs):
        pytest.fail("httpx2.post should not be called - there's no password to send")

    monkeypatch.setattr(httpx2, "post", fake_post)

    remote = Remote(remotes, address)
    with pytest.raises(RemoteSsoRequiredError):
        remote.login()

    assert isinstance(remote.last_error, RemoteSsoRequiredError)


@pytest.mark.unit
def test_login_raises_sso_required_for_an_oidc_remote_with_an_expired_refresh_token(address, remotes, monkeypatch):
    address.auth_method = AuthType.OIDC
    address.refresh_token = make_expired_token()

    def fake_post(**kwargs):
        pytest.fail("httpx2.post should not be called - there's no password to send")

    monkeypatch.setattr(httpx2, "post", fake_post)

    remote = Remote(remotes, address)
    with pytest.raises(RemoteSsoRequiredError):
        remote.login()


@pytest.mark.unit
def test_login_raises_sso_required_for_an_oidc_remote_when_the_refresh_call_fails(address, remotes, monkeypatch):
    """Regression-shaped: a valid-looking but server-rejected refresh_token must raise
    RemoteSsoRequiredError, mirroring test_login_falls_back_to_full_login_when_refresh_request_fails
    for a password remote - but here there's no password to fall back to, only an interactive login."""
    address.auth_method = AuthType.OIDC
    address.refresh_token = make_token()

    def fake_post(url, json, timeout):
        raise httpx2.ConnectError("boom")

    monkeypatch.setattr(httpx2, "post", fake_post)

    remote = Remote(remotes, address)
    with pytest.raises(RemoteSsoRequiredError):
        remote.login()


@pytest.mark.unit
def test_login_for_an_oidc_remote_with_a_valid_refresh_token_refreshes_normally(address, remotes, monkeypatch):
    """The cheap refresh path is entirely agnostic to auth_method - an OIDC remote with a
    still-valid Pytre refresh_token behaves exactly like a password remote, no browser involved."""
    address.auth_method = AuthType.OIDC
    address.refresh_token = make_token()
    captured = {}

    def fake_post(url, json, timeout):
        captured["url"] = url
        return FakeResponse({"access_token": "new-access"})

    monkeypatch.setattr(httpx2, "post", fake_post)

    result = Remote(remotes, address).login()

    assert result is True
    assert captured["url"] == "http://127.0.0.1:8000/refresh"
    assert address.access_token == "new-access"


@pytest.mark.unit
def test_login_for_a_basic_remote_is_unaffected_by_the_sso_branch(address, remotes, monkeypatch):
    """Non-regression: auth_method defaults to AuthType.BASIC, so every pre-existing password
    remote must keep going straight to /login, never hitting the new OIDC branch."""
    assert address.auth_method is AuthType.BASIC
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: FakeResponse({"refresh_token": "r1", "access_token": "a1"}))

    result = Remote(remotes, address).login()

    assert result is True
    assert address.refresh_token == "r1"
    assert address.access_token == "a1"


# ================================================================================
# Remote.auth_headers
# ================================================================================


@pytest.mark.unit
def test_auth_headers_includes_bearer_token(address, remotes):
    address.access_token = "abc123"

    assert Remote(remotes, address).auth_headers == {"Authorization": "Bearer abc123"}


@pytest.mark.unit
def test_auth_headers_with_no_token_omits_authorization_header(address, remotes):
    """Regression: `Authorization: Bearer ` (empty token, trailing space) is rejected by
    httpx2/h11 as an illegal header value before the request ever reaches the server -
    confirmed empirically against a real HTTP server (LocalProtocolError). Omitting the
    header entirely is syntactically valid and the server already treats a missing header
    the same as an invalid one (401), so "missing" and "expired" still share the same
    retry path in get_authenticated()/execute()."""
    assert Remote(remotes, address).auth_headers == {}


# ================================================================================
# Remote.get_authenticated
# ================================================================================


@pytest.mark.unit
def test_get_authenticated_returns_response_without_retry_on_success(address, remotes, monkeypatch):
    """A valid access_token already in hand: get_authenticated() does exactly one GET, no
    login, no retry."""
    address.access_token = make_token()
    calls = []

    def fake_get(**kwargs):
        calls.append(kwargs)
        return FakeResponse({"ok": True}, status_code=200)

    monkeypatch.setattr(httpx2, "get", fake_get)

    response = Remote(remotes, address).get_authenticated("http://example.com:8000/servers")

    assert response.json() == {"ok": True}
    assert len(calls) == 1  # regression: used to always GET twice, even on immediate success


@pytest.mark.unit
def test_get_authenticated_sends_bearer_header_and_params(address, remotes, monkeypatch):
    address.access_token = make_token()
    captured = {}

    def fake_get(url, params, headers, timeout):
        captured["url"] = url
        captured["params"] = params
        captured["headers"] = headers
        return FakeResponse(status_code=200)

    monkeypatch.setattr(httpx2, "get", fake_get)

    Remote(remotes, address).get_authenticated("http://example.com:8000/queries", params={"server_id": "s1"})

    assert captured["url"] == "http://example.com:8000/queries"
    assert captured["params"] == {"server_id": "s1"}
    assert captured["headers"] == {"Authorization": f"Bearer {address.access_token}"}


@pytest.mark.unit
def test_get_authenticated_logs_in_first_when_no_valid_token_yet(address, remotes, monkeypatch, auto_login_ok):
    """Regression: the very first call, before any access_token has ever been obtained, must
    not attempt a GET with an empty/invalid Bearer header - get_authenticated() must log in
    first and only then GET, with the freshly obtained token."""
    get_calls = []

    def fake_get(url, params, headers, timeout):
        get_calls.append(headers)
        return FakeResponse({"ok": True}, status_code=200)

    monkeypatch.setattr(httpx2, "get", fake_get)

    Remote(remotes, address).get_authenticated("http://example.com:8000/servers")

    assert len(get_calls) == 1
    assert get_calls[0] == {"Authorization": "Bearer a1"}


@pytest.mark.unit
def test_get_authenticated_relogs_in_and_retries_once_on_401(address, remotes, monkeypatch):
    address.access_token = make_token()
    get_responses = iter([FakeResponse(status_code=401), FakeResponse({"ok": True}, status_code=200)])
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: next(get_responses))
    monkeypatch.setattr(
        httpx2, "post", lambda **kwargs: FakeResponse({"refresh_token": "r1", "access_token": "new-token"})
    )

    response = Remote(remotes, address).get_authenticated("http://example.com:8000/servers")

    assert response.json() == {"ok": True}
    assert address.access_token == "new-token"


@pytest.mark.unit
def test_get_authenticated_raises_remote_request_error_if_login_fails_after_401(address, remotes, monkeypatch):
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse(status_code=401))

    def fake_post(**kwargs):
        raise httpx2.ConnectError("boom")

    monkeypatch.setattr(httpx2, "post", fake_post)

    with pytest.raises(RemoteRequestError):
        Remote(remotes, address).get_authenticated("http://example.com:8000/servers")


@pytest.mark.unit
def test_get_authenticated_raises_remote_auth_error_if_login_fails_with_bad_credentials_after_401(
    address, remotes, monkeypatch
):
    """Distinct from the network-failure case above - a 401 on /login itself means the
    credentials are wrong, not that the remote is unreachable."""
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse(status_code=401))
    error = status_error(401)
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: FakeResponse(status_error=error))

    with pytest.raises(RemoteAuthError):
        Remote(remotes, address).get_authenticated("http://example.com:8000/servers")


# ================================================================================
# Remotes deployed by the administrator
# ================================================================================


@pytest.mark.unit
def test_login_without_password_raises_without_any_network_call(remotes, monkeypatch):
    """An empty login would count as a failed attempt for the server's sign-in throttling"""
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: pytest.fail("no request expected"))
    remote = Remote(remotes, RemoteAddress(url="http://127.0.0.1", port=8000, username="alice"))

    with pytest.raises(RemoteAuthError, match="No password saved"):
        remote.login()

    assert isinstance(remote.last_error, RemoteAuthError)


# ================================================================================
# Remote.login() one thread at a time, Remote.ensure_session()
# ================================================================================


@pytest.mark.unit
def test_login_from_two_threads_at_once_refreshes_once(address, remotes, monkeypatch):
    """A refresh token is used once only: a second refresh with it would have the session revoked as stolen"""
    address.refresh_token = make_token()
    posts: list[str] = []

    def slow_refresh(url, json, timeout):
        posts.append(url)
        time.sleep(0.3)  # the other thread asks meanwhile
        return FakeResponse({"refresh_token": make_token(), "access_token": make_token()})

    monkeypatch.setattr(httpx2, "post", slow_refresh)
    remote = Remote(remotes, address)
    threads = [threading.Thread(target=remote.login) for _ in range(2)]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert len(posts) == 1
    assert address.access_token_is_valid()


class _SignInServer:
    """Answers /refresh and /login with the tokens set by the test, recording the routes asked for, and /health,
    counted apart. Its answers carry a Date header once the test sets how far ahead its clock is."""

    def __init__(self, monkeypatch) -> None:
        self.routes: list[str] = []
        self.health_checks = 0
        self.refresh_answer = token_expiring_in(timedelta(days=7))
        self.login_answer = token_expiring_in(timedelta(days=30))
        self.clock_ahead: timedelta | None = None  # no Date header while None
        monkeypatch.setattr(httpx2, "post", self.post)
        monkeypatch.setattr(httpx2, "get", self.get)

    def _headers(self) -> dict[str, str]:
        return date_header(self.clock_ahead) if self.clock_ahead is not None else {}

    def post(self, url: str, json: dict, timeout: float) -> FakeResponse:
        route = url.rsplit("/", 1)[-1]
        self.routes.append(route)
        refresh_token = self.refresh_answer if route == "refresh" else self.login_answer
        answer = {"refresh_token": refresh_token, "access_token": make_token()}
        return FakeResponse(answer, headers=self._headers())

    def get(self, url: str, timeout: float) -> FakeResponse:
        assert url.endswith("/health"), f"unexpected GET {url}"
        self.health_checks += 1
        return FakeResponse({"status": "ok"}, headers=self._headers())


@pytest.mark.unit
def test_ensure_session_does_nothing_while_both_tokens_last(address, remotes, monkeypatch):
    server = _SignInServer(monkeypatch)
    address.refresh_token = token_expiring_in(timedelta(days=5))
    address.access_token = make_token()

    Remote(remotes, address).ensure_session()

    assert server.routes == []


@pytest.mark.unit
def test_ensure_session_refreshes_an_access_token_about_to_expire(address, remotes, monkeypatch):
    server = _SignInServer(monkeypatch)
    address.refresh_token = token_expiring_in(timedelta(days=5))
    address.access_token = token_expiring_in(timedelta(minutes=2))

    Remote(remotes, address).ensure_session()

    assert server.routes == ["refresh"]
    assert address.access_token_is_valid(remotes_module.ACCESS_MIN_REMAINING)


@pytest.mark.unit
def test_ensure_session_keeps_a_session_its_refresh_pushes_back(address, remotes, monkeypatch):
    """An idle session, or an SSO one its IdP confirmed: the refresh moves its end far enough"""
    server = _SignInServer(monkeypatch)
    server.refresh_answer = token_expiring_in(timedelta(days=7))
    address.refresh_token = token_expiring_in(timedelta(hours=1))
    address.access_token = make_token()

    Remote(remotes, address).ensure_session()

    assert server.routes == ["refresh"]


@pytest.mark.unit
def test_ensure_session_signs_in_again_when_the_session_still_ends_too_soon(address, remotes, monkeypatch):
    """The lifetime of a session reached: only a new one lasts, signed in with the saved password"""
    server = _SignInServer(monkeypatch)
    server.refresh_answer = token_expiring_in(timedelta(hours=1))
    address.refresh_token = token_expiring_in(timedelta(hours=1))
    address.access_token = make_token()

    Remote(remotes, address).ensure_session()

    assert server.routes == ["refresh", "login"]
    assert address.refresh_token_is_valid(remotes_module.SESSION_MIN_REMAINING)


@pytest.mark.unit
def test_ensure_session_without_a_saved_password_asks_for_a_sign_in(address, remotes, monkeypatch):
    server = _SignInServer(monkeypatch)
    server.refresh_answer = token_expiring_in(timedelta(hours=1))
    address.refresh_token = token_expiring_in(timedelta(hours=1))
    address.access_token = make_token()
    address.password = ""

    with pytest.raises(RemoteAuthError):
        Remote(remotes, address).ensure_session()

    assert server.routes == ["refresh"]


# ================================================================================
# The server's clock: noted from its answers, the tokens judged by it
# ================================================================================

_AN_HOUR = timedelta(hours=1)


def _close_to(offset: timedelta | None, expected: timedelta) -> bool:
    """Whether `offset` is `expected`, give or take the second of the Date header and the time of the test"""
    return offset is not None and abs(offset - expected) < timedelta(seconds=2)


@pytest.mark.unit
def test_check_health_notes_the_server_s_clock(address, remotes, monkeypatch):
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse({"status": "ok"}, headers=date_header(_AN_HOUR)))

    Remote(remotes, address).check_health()

    assert _close_to(address.clock.offset, _AN_HOUR)


@pytest.mark.unit
@pytest.mark.parametrize("new_session", [False, True], ids=["refresh", "login"])
def test_signing_in_notes_the_server_s_clock(address, remotes, monkeypatch, new_session):
    server = _SignInServer(monkeypatch)
    server.clock_ahead = _AN_HOUR
    address.refresh_token = token_expiring_in(timedelta(days=5))

    Remote(remotes, address).login(new_session=new_session)

    assert server.routes == ["login" if new_session else "refresh"]
    assert _close_to(address.clock.offset, _AN_HOUR)


@pytest.mark.unit
def test_get_authenticated_notes_the_server_s_clock(address, remotes, monkeypatch):
    address.access_token = make_token()
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse({}, headers=date_header(-_AN_HOUR)))

    Remote(remotes, address).get_authenticated("http://127.0.0.1:8000/servers")

    assert _close_to(address.clock.offset, -_AN_HOUR)


@pytest.mark.unit
def test_ensure_session_renews_an_access_token_expired_for_the_server_on_a_computer_behind(
    address, remotes, monkeypatch
):
    """The case of a computer an hour behind: by its clock the access token lasts long enough, by the server's it
    expired - the execution would be refused with a 401 its process can't recover from"""
    server = _SignInServer(monkeypatch)
    server.clock_ahead = _AN_HOUR
    address.refresh_token = token_expiring_in(timedelta(days=5))
    address.access_token = token_expiring_in(timedelta(minutes=20))  # by this computer's clock

    Remote(remotes, address).ensure_session()

    assert server.health_checks == 1  # nothing read from the server yet: its clock first
    assert server.routes == ["refresh"]


@pytest.mark.unit
def test_ensure_session_reads_the_server_s_clock_only_while_unknown(address, remotes, monkeypatch):
    server = _SignInServer(monkeypatch)
    address.refresh_token = token_expiring_in(timedelta(days=5))
    address.access_token = make_token()
    address.clock.offset = timedelta(0)

    Remote(remotes, address).ensure_session()

    assert server.health_checks == 0
    assert server.routes == []


@pytest.mark.unit
def test_ensure_session_goes_on_when_the_server_can_t_be_reached_for_its_clock(address, remotes, monkeypatch):
    """Judged by this computer's clock then, as before: the sign-in or the execution reports the server unreachable"""
    server = _SignInServer(monkeypatch)
    address.refresh_token = token_expiring_in(timedelta(days=5))
    address.access_token = make_token()

    def unreachable(**kwargs):
        raise httpx2.ConnectError("boom")

    monkeypatch.setattr(httpx2, "get", unreachable)

    Remote(remotes, address).ensure_session()

    assert address.clock.offset is None
    assert server.routes == []


# ================================================================================
# Plain HTTP refused by the remote
# ================================================================================


@pytest.mark.unit
def test_login_never_sends_the_password_after_a_refresh_refused_over_plain_http(address, remotes, monkeypatch):
    address.refresh_token = make_token()
    sent: list[str] = []

    def fake_post(url, json, timeout):
        sent.append(url.rsplit("/", 1)[-1])
        return refused_over_plain_http()

    monkeypatch.setattr(httpx2, "post", fake_post)
    remote = Remote(remotes, address)

    with pytest.raises(RemoteInsecureChannelError, match="requires HTTPS"):
        remote.login()

    assert sent == ["refresh"]
    assert isinstance(remote.last_error, RemoteInsecureChannelError)


@pytest.mark.unit
def test_a_login_refused_over_plain_http_isnt_taken_for_a_wrong_password(address, remotes, monkeypatch):
    """No new prompt for the password, and the session the remote had is kept"""
    address.refresh_token = refresh_token = make_token()
    monkeypatch.setattr(httpx2, "post", refused_over_plain_http)
    remote = Remote(remotes, address)

    with pytest.raises(RemoteInsecureChannelError) as exc_info:
        remote.login(new_session=True)  # straight to /login

    assert not isinstance(exc_info.value, RemoteAuthError)
    assert address.refresh_token == refresh_token
    assert address.password == "secret"


@pytest.mark.unit
def test_check_health_tells_a_proxy_redirecting_to_https(address, remotes, monkeypatch):
    error = httpx2.HTTPStatusError(
        "308", request=httpx2.Request("GET", "http://x"), response=http_answer(308, headers={"Location": "https://x/"})
    )
    monkeypatch.setattr(httpx2, "get", lambda **kwargs: FakeResponse(status_code=308, status_error=error))
    remote = Remote(remotes, address)

    with pytest.raises(RemoteInsecureChannelError, match="requires HTTPS"):
        remote.check_health()

    assert isinstance(remote.last_error, RemoteInsecureChannelError)


# ================================================================================
# Remote.login: local sign-in
# ================================================================================


@pytest.fixture
def local_address() -> RemoteAddress:
    return RemoteAddress(url="http://127.0.0.1", port=8000, username="alice", auth_method=AuthType.LOCAL)


@pytest.fixture
def channel(monkeypatch) -> list[int]:
    """The local sign-in channel faked: a new session at each call. Returns the ports asked for."""
    ports: list[int] = []

    def fake_request_local_session(port: int) -> SessionTokens:
        ports.append(port)
        return SessionTokens(make_token(), make_token())

    monkeypatch.setattr(remotes_module, "request_local_session", fake_request_local_session)
    return ports


@pytest.fixture
def no_login_route(monkeypatch) -> None:
    """A Local remote never sends anything to /login: no password"""

    def fake_post(url, json, timeout):
        assert not url.endswith("/login"), "a Local remote called /login"
        return FakeResponse(status_code=401, status_error=status_error(401))

    monkeypatch.setattr(httpx2, "post", fake_post)


@pytest.mark.unit
@pytest.mark.usefixtures("no_login_route")
def test_local_remote_without_session_signs_in_through_the_channel(local_address, remotes, channel):
    remote = Remote(remotes, local_address)

    assert remote.login() is True

    assert channel == [8000]  # the channel of the remote's port
    assert local_address.refresh_token_is_valid() and local_address.access_token_is_valid()
    assert remote.last_error is None
    saved = read_remotes_file(remotes.remotes_file)[remote.uuid]
    assert REMOTES_CIPHER.decrypt(saved["token"]) == local_address.refresh_token


@pytest.mark.unit
@pytest.mark.usefixtures("no_login_route")
def test_local_remote_signs_in_again_through_the_channel_once_its_refresh_is_refused(local_address, remotes, channel):
    """A session ended or revoked: the channel opens a new one, never a password prompt"""
    local_address.refresh_token = make_token()

    assert Remote(remotes, local_address).login() is True

    assert channel == [8000]


@pytest.mark.unit
def test_local_remote_with_a_session_only_refreshes(local_address, remotes, channel, monkeypatch):
    local_address.refresh_token = make_token()
    monkeypatch.setattr(httpx2, "post", lambda **kwargs: FakeResponse({"access_token": make_token()}))

    assert Remote(remotes, local_address).login() is True

    assert channel == []


@pytest.mark.unit
def test_local_remote_takes_the_name_the_server_gives(local_address, remotes, monkeypatch):
    """As for SSO: the account as the server names it, e.g. if the case of its name differs"""
    local_address.username = "ALICE"
    monkeypatch.setattr(
        remotes_module, "request_local_session", lambda port: SessionTokens(make_token(), make_token())
    )  # tokens of "alice"

    Remote(remotes, local_address).login(new_session=True)

    assert local_address.username == "alice"


@pytest.mark.unit
@pytest.mark.parametrize(
    "channel_error, expected",
    [
        pytest.param(LocalSignInRefusedError("No account 'alice'"), RemoteLocalSignInError, id="refused"),
        pytest.param(LocalChannelUnavailableError("No server"), RemoteRequestError, id="no_server"),
    ],
)
def test_local_sign_in_failure(local_address, remotes, monkeypatch, channel_error, expected):
    """Never a RemoteAuthError: the client would ask for a password, of no use to a Local remote"""
    local_address.refresh_token, local_address.access_token = make_expired_token(), make_expired_token()

    def failing_channel(port: int) -> SessionTokens:
        raise channel_error

    monkeypatch.setattr(remotes_module, "request_local_session", failing_channel)
    remote = Remote(remotes, local_address)

    with pytest.raises(expected) as raised:
        remote.login(new_session=True)

    assert not isinstance(raised.value, RemoteAuthError)
    assert remote.last_error is raised.value
    assert (local_address.refresh_token, local_address.access_token) == ("", "")


@pytest.mark.unit
def test_local_remote_of_another_machine_never_uses_the_channel(local_address, remotes, channel):
    """The tokens of the channel would be sent to that machine: e.g. an address changed in memory"""
    local_address.url = "https://pytre.example.com"
    remote = Remote(remotes, local_address)

    with pytest.raises(RemoteLocalSignInError, match="isn't this machine's"):
        remote.login(new_session=True)

    assert channel == []
