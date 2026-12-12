"""
Tests for Pytre_Server/app.py
"""

import logging
import sys

import pytest
from fastapi.testclient import TestClient

import Pytre_Core.kee as kee_module
from Pytre_Core.local_channel import LocalChannelServer, request_local_session
from Pytre_Core.local_channel_protocol import LocalChannelError, LocalChannelUnavailableError, LocalSignInRefusedError
from Pytre_Server.app import create_app
from tests.integration.conftest import TEST_DB_PASSWORD, TEST_DB_PATH

channel_supported = pytest.mark.skipif(
    sys.platform != "win32" and not sys.platform.startswith("linux"), reason="no local sign-in channel"
)


@pytest.fixture(autouse=True)
def test_database(monkeypatch):
    monkeypatch.setattr(kee_module, "KEE_FILE", TEST_DB_PATH)


def messages(caplog, text: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == text]


# ================================================================================
# Startup and shutdown
# ================================================================================


def test_create_app_logs_the_settings_database_used(caplog):
    """Run as a service from the sources, a wrong working directory gives a new empty database: the log shows it,
    even if the startup fails afterwards"""
    with caplog.at_level(logging.INFO):
        create_app(master_key=TEST_DB_PASSWORD)

    [told] = messages(caplog, f"Settings database used: {TEST_DB_PATH}")
    assert told.levelno == logging.INFO
    assert messages(caplog, "Server started") == []  # not started yet: see _lifespan()


def test_server_started_is_logged_once_the_startup_is_done(caplog):
    with caplog.at_level(logging.INFO), TestClient(create_app(master_key=TEST_DB_PASSWORD)) as client:
        assert client.get("/health").status_code == 200

    [told] = messages(caplog, "Server started")
    assert told.levelno == logging.INFO


@channel_supported
def test_local_sign_in_channel_is_open_while_the_server_runs(channel_port):
    app = create_app(master_key=TEST_DB_PASSWORD, local_sign_in_port=channel_port)

    with TestClient(app):
        with pytest.raises(LocalSignInRefusedError):  # the server answers: no Local account in the test database
            request_local_session(channel_port)

    with pytest.raises(LocalChannelUnavailableError):  # closed with the server
        request_local_session(channel_port)


@channel_supported
def test_server_without_the_option_opens_no_channel(channel_port):
    with TestClient(create_app(master_key=TEST_DB_PASSWORD)):
        with pytest.raises(LocalChannelUnavailableError):
            request_local_session(channel_port)


@channel_supported
def test_server_doesnt_start_when_its_local_sign_in_channel_is_taken(channel_port, caplog):
    """E.g. a fake channel made by another user of the machine while the server was stopped"""
    squatter = LocalChannelServer(channel_port, lambda account: {})
    squatter.open()
    app = create_app(master_key=TEST_DB_PASSWORD, local_sign_in_port=channel_port)

    try:
        with caplog.at_level(logging.INFO), pytest.raises(LocalChannelError):
            with TestClient(app):
                pass
    finally:
        squatter.close()

    [critical] = [r for r in caplog.records if r.levelno == logging.CRITICAL]
    assert critical.getMessage().startswith("Local sign-in can't start, stopping the server: ")
    assert messages(caplog, "Server started") == []
