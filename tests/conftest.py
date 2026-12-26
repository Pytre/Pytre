import logging
import random
from unittest.mock import Mock

import keyring
import keyring.errors
import pytest
from cryptography.fernet import Fernet

from Pytre_Core.utils import LOGGER_ROOT_NAME

# ================================================================================
# Fixtures for the file tests
# ================================================================================


@pytest.fixture
def temp_dir(tmp_path):
    """Temporary directory for test files"""
    return tmp_path


@pytest.fixture
def channel_port() -> int:
    """A port whose local sign-in channel is free: the channels are named after the port, see channel_name(), and
    the tests of the parallel workers share the machine"""
    return random.randint(20000, 60000)


# ================================================================================
# System keyring isolation
# ================================================================================


@pytest.fixture(autouse=True)
def fake_keyring(monkeypatch):
    """In-memory stand-in for the OS keyring backend, applied to every test - never touches the
    real system credential store, and works on machines without any backend (CI runners)."""
    store: dict[tuple[str, str], str] = {}

    def fake_get_password(service, username):
        return store.get((service, username))

    def fake_set_password(service, username, password):
        store[(service, username)] = password

    def fake_delete_password(service, username):
        if (service, username) not in store:
            raise keyring.errors.PasswordDeleteError("not found")
        del store[(service, username)]

    monkeypatch.setattr(keyring, "get_password", fake_get_password)
    monkeypatch.setattr(keyring, "set_password", fake_set_password)
    monkeypatch.setattr(keyring, "delete_password", fake_delete_password)

    return store


# ================================================================================
# Shared "Pytre" logger isolation
# ================================================================================


@pytest.fixture
def pristine_pytre_logger():
    """Runs the test with the shared "Pytre" logger as in a fresh process - no handler, NOTSET level -
    then puts back the original state and closes any handler the test added.

    Restoring only after the test isn't enough: the logger is process-global, and any earlier test of the
    same pytest-xdist worker may already have changed it - every create_app() call attaches a LogBufferHandler
    and lowers the level to DEBUG for the whole process. Which tests share a worker depends on the number of
    workers, so a test relying on the logger's initial state would pass or fail from one machine to another."""
    yield from _pristine_logger(LOGGER_ROOT_NAME)


@pytest.fixture
def pristine_audit_logger():
    """Same as pristine_pytre_logger, for the "Pytre.audit" logger: setup_audit_file_logging() attaches its
    handler and sets its level there, not on "Pytre"."""
    yield from _pristine_logger(f"{LOGGER_ROOT_NAME}.audit")


def audit_records(caplog, event: str | None = None) -> list[logging.LogRecord]:
    """The records logged by audit() that caplog captured, only those of `event` if given"""
    records = [r for r in caplog.records if r.name == f"{LOGGER_ROOT_NAME}.audit"]
    return [r for r in records if event is None or audit_fields(r)["event"] == event]


def audit_fields(record: logging.LogRecord) -> dict:
    """The fields audit() passed apart, through `extra`"""
    return getattr(record, "audit")


def _pristine_logger(name: str):
    logger = logging.getLogger(name)
    original_handlers = list(logger.handlers)
    original_level = logger.level

    for handler in original_handlers:
        logger.removeHandler(handler)
    logger.setLevel(logging.NOTSET)

    yield logger

    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    for handler in original_handlers:
        logger.addHandler(handler)
    logger.setLevel(original_level)


# ================================================================================
# Fixtures for the encryption tests (credentials.py)
# ================================================================================


@pytest.fixture
def test_encryption_key():
    """Generate test Fernet key"""
    return Fernet.generate_key()


@pytest.fixture
def encrypted_test_file(tmp_path, test_encryption_key):
    """Create encrypted file for testing"""
    file_path = tmp_path / "test_encrypted.bin"
    cipher = Fernet(test_encryption_key)
    encrypted = cipher.encrypt(b"test password")
    file_path.write_bytes(encrypted)
    return file_path


# ================================================================================
# Fixtures for the KeePass tests (mock database)
# ================================================================================


@pytest.fixture
def mock_keepass_db():
    """Mock KeePass database for testing without real DB dependency"""
    mock_db = Mock()
    mock_db.root_group = Mock()

    # Mock groups
    mock_settings_group = Mock()
    mock_users_group = Mock()
    mock_servers_group = Mock()

    mock_db.find_groups.return_value = [mock_settings_group, mock_users_group, mock_servers_group]

    return mock_db


@pytest.fixture
def mock_kee_entry():
    """Mock KeePass entry for testing"""
    mock_entry = Mock()
    mock_entry.username = "test_user"
    mock_entry.password = "test_password"
    mock_entry.title = "Test Entry"
    mock_entry.custom_properties = {}
    mock_entry.tags = []

    def get_custom_property(key):
        return mock_entry.custom_properties.get(key, None)

    def set_custom_property(key, value):
        mock_entry.custom_properties[key] = value

    mock_entry.get_custom_property = get_custom_property
    mock_entry.set_custom_property = set_custom_property

    return mock_entry


# ================================================================================
# Fixtures for the SQL query tests
# ================================================================================


@pytest.fixture
def sample_query_file(tmp_path):
    """Create sample SQL query file with metadata for testing"""
    query_file = tmp_path / "test_query.sql"
    content = """-- code: TEST01
-- description: Test Query
-- servers: SERVER1, SERVER2
-- groups: ADMIN
-- hide: 0

DECLARE
@param_id int as 123 -- ID parameter
@param_name nvarchar(50) as N'test' -- Name parameter
;

SELECT * FROM TestTable
WHERE id = @param_id AND name = @param_name
"""
    query_file.write_text(content, encoding="utf-8")
    return query_file


@pytest.fixture
def sample_csv_servers(tmp_path):
    """Create sample CSV for server import testing"""
    csv_file = tmp_path / "servers.csv"
    content = """id;server_type;host;port;database
TEST_MSSQL;MSSQL;localhost;1433;testdb
TEST_PG;PostgreSQL;localhost;5432;testdb"""
    csv_file.write_text(content, encoding="latin-1")
    return csv_file


@pytest.fixture
def sample_csv_users(tmp_path):
    """Create sample CSV for user import testing"""
    csv_file = tmp_path / "users.csv"
    content = """id;display name;admin;groups
user1;Test User 1;1;admin,users
user2;Test User 2;0;users"""
    csv_file.write_text(content, encoding="latin-1")
    return csv_file
