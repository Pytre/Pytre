"""
Tests for Pytre_Core/sso.py - Pytre_Client's mediated-mode SSO login: the loopback HTTP listener
(LoopbackListener) and the full login orchestration (login_via_browser()).

create_s256_code_challenge()/new_token() aren't re-tested here - they're Authlib's and the
project's own already-proven functions (new_token() is covered by test_oidc_client.py) - these
tests focus on what's actually new: the loopback listener's request handling/timeout/cancellation,
and login_via_browser()'s orchestration logic.
"""

import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from authlib.oauth2.rfc7636 import create_s256_code_challenge

import Pytre_Core.i18n as i18n
import Pytre_Core.sso as sso_module
from Pytre_Core.about import APP_NAME
from Pytre_Core.i18n import translated_msg
from Pytre_Core.remote_protocol import SsoErrorCode
from Pytre_Core.sso import (
    SSO_ERROR_DEFAULT_MSG,
    SSO_ERROR_MESSAGES,
    LoopbackListener,
    SsoLoginCancelled,
    SsoLoginError,
    login_via_browser,
    sso_error_msgid,
)

pytestmark = pytest.mark.unit

SERVER_URL = "http://pytre.example.com"
_REAL_GET = httpx2.get  # the loopback requests of the tests go through it


def _response(status: int, json_data: dict | None = None, headers: dict | None = None) -> httpx2.Response:
    return httpx2.Response(status, json=json_data, headers=headers, request=httpx2.Request("GET", SERVER_URL))


@pytest.fixture(autouse=True)
def server_get(monkeypatch) -> dict[str, Any]:
    """The GET requests to the server, before the browser opens: answered as a server accepting the request unless
    a test sets `response`, their URLs kept in `urls`. The requests to the loopback listener stay real."""
    server: dict[str, Any] = {"response": _response(200, {"sso_enabled": True}), "urls": []}

    def fake_get(url, **kwargs):
        if not url.startswith(SERVER_URL):
            return _REAL_GET(url=url, **kwargs)
        server["urls"].append(url)
        if isinstance(server["response"], Exception):
            raise server["response"]
        return server["response"]

    monkeypatch.setattr(httpx2, "get", fake_get)
    return server


class _FakeResponse:
    """Minimal stand-in for httpx2.Response - only what login_via_browser() actually uses."""

    def __init__(self, json_data=None, status_error: Exception | None = None):
        self._json_data = json_data
        self._status_error = status_error

    def raise_for_status(self) -> None:
        if self._status_error is not None:
            raise self._status_error

    def json(self):
        return self._json_data


def _fire_loopback_request(port: int, **params) -> None:
    """Hits the loopback listener's own port with the given query params, from a background
    thread - simulates the browser's redirect back after the server/IdP finished. Must run in a
    separate thread: the full request/response round trip only completes once the listener's own
    wait_for_result() processes it, so firing it synchronously here would deadlock."""

    def fire():
        httpx2.get(url=f"http://127.0.0.1:{port}/", params=params, timeout=5)

    threading.Thread(target=fire, daemon=True).start()


def _open_browser_that_calls_back(**params):
    """Returns an open_browser(url) callable that extracts port/state from the /login/sso/start
    URL it's given and immediately fires a loopback request carrying `params` (plus that same
    state, unless overridden) - simulates a successful (or failed) browser round trip without a
    real browser or network."""

    def open_browser(url: str) -> None:
        query = parse_qs(urlparse(url).query)
        port = int(query["port"][0])
        state = query["state"][0]
        final_params = {"state": state, **params}
        _fire_loopback_request(port, **final_params)

    return open_browser


# ================================================================================
# LoopbackListener
# ================================================================================


def test_loopback_listener_captures_code_and_state_from_a_real_request():
    listener = LoopbackListener(timeout_secs=5)
    _fire_loopback_request(listener.port, code="abc123", state="xyz789")

    result = listener.wait_for_result()

    assert result.code == "abc123"
    assert result.state == "xyz789"
    assert result.error is None
    assert result.cancelled is False


def test_loopback_listener_tells_the_browser_it_can_be_closed_in_the_language_of_the_texts(monkeypatch):
    """The page is built when the browser comes back, in the client's process: translated there"""
    monkeypatch.setattr(sso_module, "_", lambda text: f"<{text}>")
    listener = LoopbackListener(timeout_secs=5)
    pages: list[str] = []

    def browser_back() -> None:
        response = _REAL_GET(url=f"http://127.0.0.1:{listener.port}/", params={"code": "c1", "state": "s1"}, timeout=5)
        pages.append(response.text)

    browser = threading.Thread(target=browser_back, daemon=True)
    browser.start()
    listener.wait_for_result()
    browser.join(timeout=5)

    [page] = pages
    assert f"<You can close this window and return to {APP_NAME}.>" in page


def test_loopback_listener_captures_an_error_param():
    listener = LoopbackListener(timeout_secs=5)
    _fire_loopback_request(listener.port, error="access_denied", state="xyz789")

    result = listener.wait_for_result()

    assert result.error == "access_denied"
    assert result.code is None


def test_loopback_listener_ignores_a_favicon_request_and_waits_for_the_real_one():
    """A browser hitting a bare URL may speculatively fetch /favicon.ico - that request must not
    be mistaken for the actual OIDC callback, or the real one would never get a chance to land."""
    listener = LoopbackListener(timeout_secs=5)

    def fire():
        httpx2.get(url=f"http://127.0.0.1:{listener.port}/favicon.ico", timeout=5)
        time.sleep(0.05)
        httpx2.get(url=f"http://127.0.0.1:{listener.port}/", params={"code": "real", "state": "s1"}, timeout=5)

    threading.Thread(target=fire, daemon=True).start()

    result = listener.wait_for_result()

    assert result.code == "real"


def test_loopback_listener_times_out_if_nothing_connects():
    listener = LoopbackListener(timeout_secs=0.3)

    with pytest.raises(SsoLoginError, match="Timed out"):
        listener.wait_for_result()


def test_loopback_listener_shutdown_from_another_thread_cancels_promptly():
    listener = LoopbackListener(timeout_secs=30)

    def cancel_soon():
        time.sleep(0.1)
        listener.shutdown()

    threading.Thread(target=cancel_soon, daemon=True).start()

    start = time.monotonic()
    with pytest.raises(SsoLoginCancelled):
        listener.wait_for_result()

    # proves shutdown() actually interrupted the wait rather than the 30s timeout elapsing on its own
    assert time.monotonic() - start < 5


def test_loopback_listener_shutdown_after_completion_does_not_raise():
    """A late/duplicate cancel click (shutdown() called after wait_for_result() already returned)
    must be a harmless no-op - the listener's socket is already closed by then."""
    listener = LoopbackListener(timeout_secs=5)
    _fire_loopback_request(listener.port, code="abc", state="s1")
    listener.wait_for_result()

    listener.shutdown()  # must not raise


# ================================================================================
# login_via_browser()
# ================================================================================


def test_login_via_browser_full_round_trip(monkeypatch):
    captured_post = {}

    def fake_post(url, json, timeout):
        captured_post["url"] = url
        captured_post["json"] = json
        return _FakeResponse({"refresh_token": "rt-abc", "access_token": "at-abc"})

    monkeypatch.setattr(httpx2, "post", fake_post)

    refresh_token, access_token = login_via_browser(
        "http://pytre.example.com", _open_browser_that_calls_back(code="the-code"), timeout_secs=5
    )

    assert refresh_token == "rt-abc"
    assert access_token == "at-abc"
    assert captured_post["url"] == "http://pytre.example.com/login/sso/token"
    assert captured_post["json"]["code"] == "the-code"


def test_login_via_browser_sends_a_code_verifier_matching_the_challenge_in_the_start_url(monkeypatch):
    """The PKCE pair must be internally consistent - whatever challenge went out in the
    /login/sso/start URL must be derivable from the verifier sent to /login/sso/token."""
    captured = {}

    def open_browser(url: str) -> None:
        query = parse_qs(urlparse(url).query)
        captured["code_challenge"] = query["code_challenge"][0]
        _fire_loopback_request(int(query["port"][0]), code="c1", state=query["state"][0])

    def fake_post(url, json, timeout):
        captured["code_verifier"] = json["code_verifier"]
        return _FakeResponse({"refresh_token": "rt", "access_token": "at"})

    monkeypatch.setattr(httpx2, "post", fake_post)

    login_via_browser("http://pytre.example.com", open_browser, timeout_secs=5)

    assert create_s256_code_challenge(captured["code_verifier"]) == captured["code_challenge"]


def test_login_via_browser_rejects_a_state_mismatch():
    """A response carrying a different state than the one we generated must never be trusted -
    whether due to a bug, a stale/replayed request, or a forged callback."""

    def open_browser(url: str) -> None:
        port = int(parse_qs(urlparse(url).query)["port"][0])
        _fire_loopback_request(port, code="c1", state="not-the-real-state")

    with pytest.raises(SsoLoginError, match="State mismatch"):
        login_via_browser("http://pytre.example.com", open_browser, timeout_secs=5)


def test_login_via_browser_shows_the_message_of_the_error_code_from_the_server():
    with pytest.raises(SsoLoginError, match=r"The identity provider refused the sign-in\."):
        login_via_browser("http://pytre.example.com", _open_browser_that_calls_back(error="denied"), timeout_secs=5)


def test_login_via_browser_never_shows_a_text_received_as_error():
    """The loopback redirect could be crafted by anyone: an older server's or an attacker's text isn't shown."""
    with pytest.raises(SsoLoginError) as exc_info:
        login_via_browser(
            "http://pytre.example.com", _open_browser_that_calls_back(error="Call the helpdesk"), timeout_secs=5
        )

    assert str(exc_info.value) == SSO_ERROR_DEFAULT_MSG


def test_login_via_browser_rejects_a_missing_code():
    """A callback that isn't an error but also doesn't carry a code (shouldn't normally happen
    server-side, but must still be handled defensively) must not proceed to the token exchange."""

    def open_browser(url: str) -> None:
        query = parse_qs(urlparse(url).query)
        _fire_loopback_request(int(query["port"][0]), state=query["state"][0])  # no code=

    with pytest.raises(SsoLoginError, match="No code received"):
        login_via_browser("http://pytre.example.com", open_browser, timeout_secs=5)


def test_login_via_browser_wraps_a_token_exchange_http_error(monkeypatch):
    def fake_post(url, json, timeout):
        response = _response(401, {"detail": "Invalid code"})
        raise httpx2.HTTPStatusError("401 Unauthorized", request=response.request, response=response)

    monkeypatch.setattr(httpx2, "post", fake_post)

    with pytest.raises(SsoLoginError, match="Couldn't exchange the code for tokens"):
        login_via_browser("http://pytre.example.com", _open_browser_that_calls_back(code="c1"), timeout_secs=5)


def test_login_via_browser_calls_on_listener_ready_before_opening_the_browser(monkeypatch):
    """on_listener_ready() is the hook a caller (the Tkinter wrapper) uses to grab a reference to
    the listener before the blocking wait, e.g. to wire up a "Cancel" button's shutdown() call -
    it must fire before the browser opens, so a near-instant cancel still has something to call."""
    call_order = []

    def on_listener_ready(listener):
        call_order.append(listener)

    def open_browser(url: str) -> None:
        call_order.append("open_browser")
        query = parse_qs(urlparse(url).query)
        _fire_loopback_request(int(query["port"][0]), code="c1", state=query["state"][0])

    monkeypatch.setattr(
        httpx2, "post", lambda url, json, timeout: _FakeResponse({"refresh_token": "rt", "access_token": "at"})
    )

    login_via_browser("http://pytre.example.com", open_browser, timeout_secs=5, on_listener_ready=on_listener_ready)

    assert isinstance(call_order[0], LoopbackListener)
    assert call_order[1] == "open_browser"


def test_login_via_browser_handles_a_trailing_slash_in_server_url(monkeypatch):
    captured = {}

    def fake_post(url, json, timeout):
        captured["url"] = url
        return _FakeResponse({"refresh_token": "rt", "access_token": "at"})

    monkeypatch.setattr(httpx2, "post", fake_post)

    login_via_browser("http://pytre.example.com/", _open_browser_that_calls_back(code="c1"), timeout_secs=5)

    assert captured["url"] == "http://pytre.example.com/login/sso/token"


# ================================================================================
# login_via_browser() - a server refusing plain HTTP
# ================================================================================

HTTPS_REQUIRED = {"detail": "This server requires HTTPS", "code": "https_required"}


def _token_pair(url, json, timeout) -> _FakeResponse:
    return _FakeResponse({"refresh_token": "r", "access_token": "a"})


def _browser_never_opened(url: str) -> None:
    raise AssertionError(f"browser opened on {url}")


def test_login_via_browser_asks_the_auth_methods_of_the_server_before_opening_the_browser(monkeypatch, server_get):
    monkeypatch.setattr(httpx2, "post", _token_pair)

    login_via_browser(f"{SERVER_URL}/", _open_browser_that_calls_back(code="c1"), timeout_secs=5)

    assert server_get["urls"] == [f"{SERVER_URL}/auth-methods"]


@pytest.mark.parametrize(
    "response",
    [_response(403, HTTPS_REQUIRED), _response(308, headers={"Location": "https://pytre.example.com/auth-methods"})],
    ids=["refused-by-the-server", "redirected-by-a-proxy"],
)
def test_login_via_browser_never_opens_the_browser_when_the_server_requires_https(server_get, response):
    """The browser would show a page saying so, while the loopback listener waited for nothing"""
    server_get["response"] = response

    with pytest.raises(SsoLoginError, match=f"{SERVER_URL} requires HTTPS"):
        login_via_browser(SERVER_URL, _browser_never_opened, timeout_secs=5)


def test_login_via_browser_never_opens_the_browser_when_the_server_is_unreachable(server_get):
    server_get["response"] = httpx2.ConnectError("refused")

    with pytest.raises(SsoLoginError, match=f"Couldn't reach {SERVER_URL}"):
        login_via_browser(SERVER_URL, _browser_never_opened, timeout_secs=5)


def test_login_via_browser_goes_on_after_any_other_answer_of_the_server(monkeypatch, server_get):
    """The browser then shows what goes wrong, e.g. SSO not configured on the server"""
    server_get["response"] = _response(404, {"detail": "Not Found"})
    monkeypatch.setattr(httpx2, "post", _token_pair)

    assert login_via_browser(SERVER_URL, _open_browser_that_calls_back(code="c1"), timeout_secs=5) == ("r", "a")


def test_login_via_browser_tells_a_code_exchange_refused_over_plain_http(monkeypatch):
    """The setting changed during the sign-in"""

    def fake_post(url, json, timeout):
        response = _response(403, HTTPS_REQUIRED)
        raise httpx2.HTTPStatusError("403 Forbidden", request=response.request, response=response)

    monkeypatch.setattr(httpx2, "post", fake_post)

    with pytest.raises(SsoLoginError, match=f"{SERVER_URL} requires HTTPS"):
        login_via_browser(SERVER_URL, _open_browser_that_calls_back(code="c1"), timeout_secs=5)


# ================================================================================
# sso_error_msgid - the code sent by the server, shown in the language of the texts
# ================================================================================


@pytest.mark.parametrize("code", [c for c in SsoErrorCode if c is not SsoErrorCode.NOT_ADMIN])
def test_sso_error_msgid_of_each_code_the_server_sends_to_the_client(code):
    assert sso_error_msgid(code) == SSO_ERROR_MESSAGES[code]


def test_sso_error_msgid_of_a_code_never_sent_to_the_client_is_the_default_one():
    """not_admin only concerns the web administration: shown anyway, it must not raise."""
    assert sso_error_msgid(SsoErrorCode.NOT_ADMIN) == SSO_ERROR_DEFAULT_MSG


@pytest.mark.parametrize("error", ["Call the helpdesk at 555-0100", "access_denied", ""])
def test_sso_error_msgid_of_any_other_text_is_the_default_one(error):
    assert sso_error_msgid(error) == SSO_ERROR_DEFAULT_MSG


@pytest.mark.parametrize(
    ("error", "message"),
    [("denied", SSO_ERROR_MESSAGES[SsoErrorCode.DENIED]), ("Call the helpdesk", SSO_ERROR_DEFAULT_MSG)],
)
def test_the_error_sent_by_the_server_is_english_in_the_logs_and_translated_when_shown(monkeypatch, error, message):
    """The messages are only marked where they're declared: translated by translated_msg() to show them"""
    with pytest.raises(SsoLoginError) as exc_info:
        login_via_browser(SERVER_URL, _open_browser_that_calls_back(error=error), timeout_secs=5)
    monkeypatch.setattr(i18n, "_", lambda text: f"<{text}>")

    assert str(exc_info.value) == message
    assert translated_msg(exc_info.value) == f"<{message}>"
