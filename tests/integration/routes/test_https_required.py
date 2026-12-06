"""
Integration tests for Pytre_Server/https_required.py - every request refused over plain HTTP, but from the server
itself, to /health, or while plain HTTP is allowed in the settings. TestClient sends its requests from `testclient`,
not a loopback address, over the scheme of its `base_url`.
"""

import logging
import shutil

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

import Pytre_Core.kee as kee_module
from Pytre_Core.kee import Kee
from Pytre_Core.remote_protocol import ApiError, ApiErrorCode
from Pytre_Core.settings import Settings
from Pytre_Server.https_required import HTTPS_REQUIRED_DETAIL
from tests.integration.conftest import (
    TEST_BASE_URL,
    TEST_DB_PASSWORD,
    TEST_DB_PATH,
    TEST_USER_PASSWORD,
    TEST_USERNAME,
    create_test_app,
)

pytestmark = pytest.mark.integration

PLAIN_HTTP_URL = "http://testserver"
REMOTE_HOST = "203.0.113.7"
BROWSER_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"


@pytest.fixture
def app(monkeypatch) -> FastAPI:
    """Its settings are changed in memory only: the committed database is never written"""
    monkeypatch.setattr(kee_module, "KEE_FILE", TEST_DB_PATH)
    return create_test_app()


def _plain_http_client(app, host: str = REMOTE_HOST) -> TestClient:
    return TestClient(app, base_url=PLAIN_HTTP_URL, client=(host, 50000))


# ================================================================================
# Refused over plain HTTP
# ================================================================================


@pytest.mark.parametrize(("method", "path"), [("GET", "/servers"), ("POST", "/login"), ("POST", "/refresh")])
def test_a_client_request_over_plain_http_is_refused_with_the_code_the_client_checks(app, method, path):
    response = _plain_http_client(app).request(method, path, json={})

    assert response.status_code == 403
    assert ApiError.from_payload(response.json()) == ApiError(ApiErrorCode.HTTPS_REQUIRED, HTTPS_REQUIRED_DETAIL)


@pytest.mark.parametrize("path", ["/", "/admin/login", "/login/sso/start?port=1&state=s&code_challenge=c"])
def test_a_browser_over_plain_http_gets_a_page_saying_https_is_required(app, path):
    response = _plain_http_client(app).get(path, headers={"Accept": BROWSER_ACCEPT}, follow_redirects=False)

    assert response.status_code == 403
    assert response.headers["content-type"].startswith("text/html")
    assert HTTPS_REQUIRED_DETAIL in response.text


def test_a_refused_sign_in_never_reaches_its_route(app, caplog):
    """No session cookie, no audit of a sign-in: the password crossed the network, nothing more happened"""
    with caplog.at_level(logging.INFO):
        response = _plain_http_client(app).post(
            "/admin/login", data={"username": TEST_USERNAME, "password": TEST_USER_PASSWORD}, follow_redirects=False
        )

    assert response.status_code == 403
    assert "set-cookie" not in response.headers
    assert not [r for r in caplog.records if r.name.endswith(".audit")]


def test_a_refusal_is_logged_with_the_host_and_the_path(app, caplog):
    with caplog.at_level(logging.INFO, logger="Pytre_Server.https_required"):
        _plain_http_client(app).get("/servers")

    [record] = [r for r in caplog.records if "plain HTTP refused" in r.getMessage()]
    assert record.levelno == logging.INFO
    assert f"from {REMOTE_HOST}: GET /servers" in record.getMessage()


# ================================================================================
# Served
# ================================================================================


def test_a_request_over_https_is_served(app):
    response = TestClient(app, base_url=TEST_BASE_URL, client=(REMOTE_HOST, 50000)).get("/admin/login")

    assert response.status_code == 200


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_a_request_from_the_server_itself_is_served_over_plain_http(app, host):
    response = _plain_http_client(app, host).get("/admin/login")

    assert response.status_code == 200


def test_a_request_through_a_proxy_on_the_server_itself_is_refused_over_plain_http(app):
    """A loopback address with a forwarding header: the proxy forwards the request of another machine"""
    client = _plain_http_client(app, "127.0.0.1")

    response = client.get("/admin/login", headers={"X-Forwarded-For": REMOTE_HOST})

    assert response.status_code == 403


@pytest.mark.parametrize("host", [REMOTE_HOST, "127.0.0.1"])
def test_health_is_served_over_plain_http_to_anyone(app, host):
    """Probed by monitoring and reverse proxies straight on uvicorn"""
    response = _plain_http_client(app, host).get("/health", headers={"X-Forwarded-For": "198.51.100.1"})

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_plain_http_allowed_in_the_settings_takes_effect_without_restart(app):
    client = _plain_http_client(app)
    settings = app.state.server.app_ctx.settings

    settings.plain_http_allowed = True
    allowed = client.get("/admin/login")
    settings.plain_http_allowed = False
    refused = client.get("/admin/login")

    assert allowed.status_code == 200
    assert refused.status_code == 403


# ================================================================================
# Behind a reverse proxy: the scheme comes from X-Forwarded-Proto, for a trusted proxy only
# ================================================================================


def _behind_proxy(app, proxy_host: str) -> TestClient:
    """As uvicorn serves the app: its ProxyHeadersMiddleware trusts the proxies of --forwarded-allow-ips only"""
    proxied = ProxyHeadersMiddleware(app, trusted_hosts="127.0.0.1")
    return TestClient(proxied, base_url=PLAIN_HTTP_URL, client=(proxy_host, 50000))  # type: ignore  # ASGI app all the same


def test_https_ended_by_a_trusted_proxy_is_served(app):
    headers = {"X-Forwarded-Proto": "https", "X-Forwarded-For": REMOTE_HOST}

    response = _behind_proxy(app, "127.0.0.1").get("/admin/login", headers=headers)

    assert response.status_code == 200


def test_https_claimed_by_an_untrusted_host_is_refused(app):
    """Anyone reaching uvicorn straight could send the header: it counts only from a proxy of --forwarded-allow-ips"""
    headers = {"X-Forwarded-Proto": "https", "X-Forwarded-For": REMOTE_HOST}

    response = _behind_proxy(app, "198.51.100.1").get("/admin/login", headers=headers)

    assert response.status_code == 403


# ================================================================================
# Startup
# ================================================================================


@pytest.mark.parametrize("allowed", [True, False])
def test_startup_tells_when_plain_http_is_allowed(monkeypatch, tmp_path, caplog, allowed):
    db_copy = tmp_path / "Pytre_test.db"
    shutil.copy(TEST_DB_PATH, db_copy)
    monkeypatch.setattr(kee_module, "KEE_FILE", db_copy)
    settings = Settings(Kee(password=TEST_DB_PASSWORD))
    settings.plain_http_allowed = allowed
    settings.save()

    with caplog.at_level(logging.INFO):
        create_test_app()

    told = [r for r in caplog.records if r.getMessage() == "Plain HTTP is allowed, see the settings"]
    assert len(told) == (1 if allowed else 0)
    assert all(r.levelno == logging.INFO for r in told)
