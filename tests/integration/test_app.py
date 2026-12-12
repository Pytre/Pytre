"""
Tests for Pytre_Server/app.py
"""

import logging

import Pytre_Core.kee as kee_module
from Pytre_Server.app import create_app
from tests.integration.conftest import TEST_DB_PASSWORD, TEST_DB_PATH


def test_startup_logs_the_settings_database_used(monkeypatch, caplog):
    """Run as a service from the sources, a wrong working directory gives a new empty database: the log shows it"""
    monkeypatch.setattr(kee_module, "KEE_FILE", TEST_DB_PATH)

    with caplog.at_level(logging.INFO):
        create_app(master_key=TEST_DB_PASSWORD)

    told = [r for r in caplog.records if r.getMessage() == f"Server started, settings database used: {TEST_DB_PATH}"]
    assert len(told) == 1
    assert told[0].levelno == logging.INFO
