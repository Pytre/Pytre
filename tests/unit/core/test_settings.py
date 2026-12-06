"""
Tests for Pytre/settings.py

REGRESSION TESTS:
- Input validation for paths
- Kee initialized in __init__ (not at class level)
"""

import pytest
import json
import logging
import shutil
from pathlib import Path
from unittest.mock import Mock, patch, MagicMock

from pykeepass.entry import Entry

import Pytre_Core.kee as kee_module
from Pytre_Core.app_folders import get_install_folder
from Pytre_Core.kee import Kee
from Pytre_Core.settings import Settings, DEFAULT_QUERIES_FOLDER, DEFAULT_LOGS_FOLDER


# ================================================================================
# Fixtures
# ================================================================================


@pytest.fixture
def mock_kee():
    """Mock Kee object with minimal structure"""
    mock = Mock()
    mock.is_ko = False
    mock.db = Mock()
    mock.db.find_entries = Mock(return_value=None)
    mock.grp_settings = Mock()
    mock.open_db = Mock(return_value=True)
    mock.save_db = Mock()
    return mock


def _entries(mock_kee, username: str = "") -> dict[str, Mock]:
    """The entries of the settings by title, created on first look-up with `username`: what save() writes stays
    readable, and a new Settings(mock_kee) reads it back"""
    entries: dict[str, Mock] = {}
    mock_kee.db.find_entries = lambda title, group, first: (
        entries.setdefault(title, Mock(spec=Entry, username=username))
    )
    return entries


@pytest.fixture
def mock_kee_entry():
    """Mock KeePass entry"""
    entry = Mock()
    entry.username = None
    entry.password = ""
    return entry


# ================================================================================
# REGRESSION TESTS - Dependency Injection
# ================================================================================


@pytest.mark.regression
def test_kee_injected_via_constructor(mock_kee):
    """
    Regression test: Kee is injected via the constructor

    Settings no longer constructs its own Kee (removed with the singleton
    pattern) - the caller (AppContext) builds and passes it in.
    """
    settings = Settings(mock_kee)

    assert settings.kee is mock_kee


# ================================================================================
# REGRESSION TESTS - Input Validation
# ================================================================================


@pytest.mark.regression
def test_queries_folder_validates_exists(mock_kee, tmp_path):
    """
    Regression test: queries_folder must exist

    If path doesn't exist, should use default.
    """
    nonexistent = tmp_path / "nonexistent"

    def mock_find_entries(title, group, first):
        entry = Mock()
        if title == "QUERIES_FOLDER":
            entry.username = str(nonexistent)  # Doesn't exist
        else:
            return None
        return entry

    mock_kee.db.find_entries = mock_find_entries

    settings = Settings(mock_kee)

    # Should use DEFAULT_QUERIES_FOLDER
    assert settings.queries_folder == DEFAULT_QUERIES_FOLDER


@pytest.mark.regression
def test_logs_folder_validates_exists(mock_kee, tmp_path):
    """logs_folder must be valid directory"""
    nonexistent = tmp_path / "nonexistent"

    def mock_find_entries(title, group, first):
        entry = Mock()
        if title == "LOGS_FOLDER":
            entry.username = str(nonexistent)
        else:
            return None
        return entry

    mock_kee.db.find_entries = mock_find_entries

    settings = Settings(mock_kee)

    # Should use default
    assert settings.logs_folder == DEFAULT_LOGS_FOLDER


# ================================================================================
# Folder Validation
# ================================================================================


@pytest.mark.unit
def test_validate_folder_valid(mock_kee, tmp_path):
    """Should accept an existing directory"""
    settings = Settings(mock_kee)

    assert settings._validate_folder(tmp_path) is True


@pytest.mark.unit
def test_validate_folder_invalid_raises_error(mock_kee, tmp_path):
    """Should reject a path that doesn't exist"""
    settings = Settings(mock_kee)
    nonexistent = tmp_path / "nonexistent"

    with pytest.raises(ValueError, match="Folder doesn't exist"):
        settings._validate_folder(nonexistent)


@pytest.mark.unit
def test_save_queries_folder_invalid_raises_error(mock_kee, tmp_path):
    """save() should raise if queries_folder doesn't exist, regardless of logs_are_on"""
    mock_entry = Mock()
    mock_entry.username = ""
    mock_kee.db.find_entries = Mock(return_value=mock_entry)

    settings = Settings(mock_kee)
    settings.queries_folder = tmp_path / "nonexistent"

    with pytest.raises(ValueError, match="Folder doesn't exist"):
        settings.save()


@pytest.mark.unit
def test_save_logs_folder_invalid_raises_error_when_logs_are_on(mock_kee, tmp_path):
    """save() should raise if logs_folder doesn't exist while logs_are_on is True"""
    mock_entry = Mock()
    mock_entry.username = ""
    mock_kee.db.find_entries = Mock(return_value=mock_entry)

    settings = Settings(mock_kee)
    settings.queries_folder = tmp_path  # valid - isolates the assertion to logs_folder
    settings.logs_are_on = True
    settings.logs_folder = tmp_path / "nonexistent"

    with pytest.raises(ValueError, match="Folder doesn't exist"):
        settings.save()


@pytest.mark.unit
def test_save_refuses_an_invalid_logs_folder_before_changing_any_entry(mock_kee, tmp_path):
    """The queries folder and the logs switch, valid, come first: an entry changed in memory but not saved would be
    written by the next save of the database, whatever is saved then"""
    entries = _entries(mock_kee, username="before")
    settings = Settings(mock_kee)
    settings.public_base_url = ""  # read as "before" from the fake entries, refused before the folders
    settings.queries_folder = tmp_path
    settings.logs_are_on = True
    settings.logs_folder = tmp_path / "nonexistent"

    with pytest.raises(ValueError, match="Folder doesn't exist"):
        settings.save()

    assert all(entry.username == "before" for entry in entries.values())
    assert not mock_kee.save_db.called


@pytest.mark.unit
def test_save_logs_folder_invalid_does_not_raise_when_logs_are_off(mock_kee, tmp_path):
    """An invalid logs_folder must not block saving while logs are disabled - it has no runtime
    effect in that case."""
    mock_entry = Mock()
    mock_entry.username = ""
    mock_kee.db.find_entries = Mock(return_value=mock_entry)

    settings = Settings(mock_kee)
    settings.queries_folder = tmp_path  # valid
    settings.logs_are_on = False
    settings.logs_folder = tmp_path / "nonexistent"

    settings.save()


# ================================================================================
# Load/Save Functionality
# ================================================================================


@pytest.mark.unit
def test_load_reads_from_keepass(mock_kee):
    """load() should read settings from KeePass database"""

    def mock_find_entries(title, group, first):
        entry = Mock()
        if title == "SETTINGS_VERSION":
            entry.username = "12"
        else:
            return None
        return entry

    mock_kee.db.find_entries = mock_find_entries

    settings = Settings(mock_kee)

    # Verify loaded values
    assert settings.settings_version == "12"


@pytest.mark.unit
def test_save_writes_to_keepass(mock_kee, tmp_path):
    """save() should write settings to KeePass database"""
    # Mock find_entries to return existing entries
    mock_entry = Mock()
    mock_entry.username = ""
    mock_kee.db.find_entries = Mock(return_value=mock_entry)

    settings = Settings(mock_kee)

    # Change a value
    settings.settings_version = "12"
    settings.queries_folder = tmp_path  # must exist - save() now validates it regardless of what changed

    # Save
    settings.save()

    # Verify
    assert mock_kee.save_db.called


@pytest.mark.unit
def test_save_creates_missing_entries(mock_kee, tmp_path):
    """save() should create entries that don't exist"""
    # Mock find_entries to return None (entry doesn't exist)
    mock_kee.db.find_entries = Mock(return_value=None)

    # Mock add_entry
    new_entry = Mock()
    new_entry.username = ""
    mock_kee.db.add_entry = Mock(return_value=new_entry)

    settings = Settings(mock_kee)
    settings.queries_folder = tmp_path  # must exist - save() now validates it regardless of what changed

    # Save
    settings.save()

    # Verify add_entry was called
    assert mock_kee.db.add_entry.called


# ================================================================================
# JWT Secret
# ================================================================================


@pytest.mark.unit
def test_jwt_secret_generated_when_missing(mock_kee):
    """load() should generate a jwt_secret when none exists in KeePass yet"""
    settings = Settings(mock_kee)

    assert settings.jwt_secret
    assert len(settings.jwt_secret) >= 32


@pytest.mark.unit
def test_jwt_secret_generation_is_persisted(mock_kee):
    """A freshly generated jwt_secret must be saved immediately, not just kept in memory -
    otherwise a new one would be generated (and all existing tokens invalidated) on every
    server restart."""
    settings = Settings(mock_kee)

    assert mock_kee.save_db.called


@pytest.mark.unit
def test_jwt_secret_not_regenerated_when_present(mock_kee):
    def mock_find_entries(title, group, first):
        entry = Mock()
        entry.username = "existing-secret-value" if title == "JWT_SECRET" else ""
        return entry

    mock_kee.db.find_entries = mock_find_entries

    settings = Settings(mock_kee)

    assert settings.jwt_secret == "existing-secret-value"
    assert not mock_kee.save_db.called


@pytest.mark.unit
def test_jwt_secret_kept_in_memory_with_a_warning_if_it_cant_be_saved(mock_kee, caplog):
    """A read-only database (e.g. hybrid client on a network share) must not prevent startup."""
    mock_kee.save_db.side_effect = PermissionError("denied")

    with caplog.at_level(logging.WARNING):
        settings = Settings(mock_kee)

    assert settings.jwt_secret
    assert any("kept in memory only" in r.message for r in caplog.records)


@pytest.mark.unit
def test_save_lets_a_write_failure_reach_the_caller(mock_kee):
    settings = Settings(mock_kee)
    settings.queries_folder = settings.logs_folder = Path.cwd()
    mock_kee.save_db.side_effect = PermissionError("denied")

    with pytest.raises(OSError, match="denied"):
        settings.save()


# ================================================================================
# Boolean Conversion (LOGS_ARE_ON)
# ================================================================================


@pytest.mark.unit
def test_logs_are_on_true_from_string(mock_kee):
    """LOGS_ARE_ON should convert 'true' string to boolean"""

    def mock_find_entries(title, group, first):
        entry = Mock()
        if title == "LOGS_ARE_ON":
            entry.username = "true"
        else:
            return None
        return entry

    mock_kee.db.find_entries = mock_find_entries

    settings = Settings(mock_kee)

    assert settings.logs_are_on is True


@pytest.mark.unit
def test_logs_are_on_false_from_string(mock_kee):
    """Any non-'true' value should become False"""

    def mock_find_entries(title, group, first):
        entry = Mock()
        if title == "LOGS_ARE_ON":
            entry.username = "false"
        else:
            return None
        return entry

    mock_kee.db.find_entries = mock_find_entries

    settings = Settings(mock_kee)

    assert settings.logs_are_on is False


# ================================================================================
# Version Control
# ================================================================================


@pytest.mark.unit
def test_ctrl_version_exact_match(mock_kee):
    """ctrl_version should return True for exact match"""
    settings = Settings(mock_kee)

    assert settings.ctrl_version("1.2.3", "1.2.3") is True


@pytest.mark.unit
def test_ctrl_version_newer(mock_kee):
    """ctrl_version should return True if current > minimum"""
    settings = Settings(mock_kee)

    assert settings.ctrl_version("1.3.0", "1.2.3") is True
    assert settings.ctrl_version("2.0.0", "1.9.9") is True


@pytest.mark.unit
def test_ctrl_version_older(mock_kee):
    """ctrl_version should return False if current < minimum"""
    settings = Settings(mock_kee)

    assert settings.ctrl_version("1.2.3", "1.2.4") is False
    assert settings.ctrl_version("1.0.0", "2.0.0") is False


@pytest.mark.unit
def test_ctrl_version_different_length(mock_kee):
    """ctrl_version should compare missing segments as 0, not fail"""
    settings = Settings(mock_kee)

    assert settings.ctrl_version("1.2", "1.2.3") is False
    assert settings.ctrl_version("1.2.3", "1.2") is True
    assert settings.ctrl_version("1.2", "1.2.0") is True
    assert settings.ctrl_version("1.2.0", "1.2") is True


@pytest.mark.unit
def test_ctrl_version_invalid_format_returns_true(mock_kee):
    """Invalid version format should not block (returns True)"""
    settings = Settings(mock_kee)

    # Should not raise error, returns True
    assert settings.ctrl_version("invalid", "1.2.3") is True


@pytest.mark.unit
def test_get_min_version_reads_json(mock_kee, tmp_path):
    """get_min_version should read version from _version_min.json"""
    settings = Settings(mock_kee)

    # Create version file
    version_file = tmp_path / "_version_min.json"
    version_data = {"application": "1.5.0", "settings": "3"}
    with open(version_file, "w", encoding="utf-8") as f:
        json.dump(version_data, f)

    app_ver, settings_ver, retrieve_failed = settings.get_min_version(tmp_path)

    assert app_ver == "1.5.0"
    assert settings_ver == "3"
    assert retrieve_failed is False


@pytest.mark.unit
def test_get_min_version_no_file_returns_defaults(mock_kee, tmp_path):
    """get_min_version without file should return default versions"""
    settings = Settings(mock_kee)

    app_ver, settings_ver, retrieve_failed = settings.get_min_version(tmp_path)

    assert app_ver == "0.0.0"
    assert settings_ver == "0"


@pytest.mark.unit
def test_get_min_version_nonexistent_folder_raises_error(mock_kee):
    """get_min_version with invalid folder should raise ValueError"""
    settings = Settings(mock_kee)

    with pytest.raises(ValueError, match="doesn't exist"):
        settings.get_min_version("/nonexistent/folder")


# ================================================================================
# Reload Functionality
# ================================================================================


@pytest.mark.unit
def test_reload_calls_load_with_reload_true(mock_kee):
    """reload() should call load(reload=True)"""
    settings = Settings(mock_kee)

    # Mock load to track if called
    with patch.object(settings, "load") as mock_load:
        settings.reload()

        # Verify load was called with reload=True
        mock_load.assert_called_once_with(reload=True)


# ================================================================================
# Error Handling
# ================================================================================


@pytest.mark.unit
def test_load_handles_db_open_failure(mock_kee):
    """load() should handle database open failure gracefully, keeping __init__ defaults"""
    mock_kee.is_ko = True  # Database failed to open

    settings = Settings(mock_kee)

    # Should not raise error
    # Settings should keep the __init__ defaults, since load() bailed out early
    assert settings.settings_version == ""
    assert settings.queries_folder == DEFAULT_QUERIES_FOLDER


@pytest.mark.unit
def test_default_folders_are_next_to_the_application():
    """Shared settings: a default in each user's home would give each workstation its own queries and logs"""
    assert DEFAULT_QUERIES_FOLDER.parent == get_install_folder()
    assert DEFAULT_LOGS_FOLDER.parent == get_install_folder()


def test_audit_fields_give_the_settings_the_web_administration_changes(mock_kee):
    settings = Settings(mock_kee)
    settings.queries_folder = Path("/srv/pytre/queries")
    settings.logs_are_on = True
    settings.logs_folder = Path("/srv/pytre/logs")
    settings.public_base_url = "https://pytre.example.com"
    settings.plain_http_allowed = True
    settings.jwt_secret = "never-followed"

    assert settings.audit_fields() == {
        "queries_folder": str(Path("/srv/pytre/queries")),
        "logs_are_on": True,
        "logs_folder": str(Path("/srv/pytre/logs")),
        "public_base_url": "https://pytre.example.com",
        "plain_http_allowed": True,
    }


# ================================================================================
# Public base URL
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("", ""),
        ("   ", ""),
        ("https://pytre.example.com", "https://pytre.example.com"),
        (" https://pytre.example.com/ ", "https://pytre.example.com"),
        ("https://example.com:8443/pytre/", "https://example.com:8443/pytre"),
        ("http://localhost:8000", "http://localhost:8000"),
    ],
)
def test_normalize_public_base_url_strips_the_address(url, expected):
    assert Settings.normalize_public_base_url(url) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "url",
    [
        "pytre.example.com",
        "ftp://pytre.example.com",
        "https://",
        "https://pytre.example.com:99999",
        "https://pytre.example.com:abc",
        "https://pytre.example.com:0",
        "https://pytre.example.com/a b",
    ],
)
def test_normalize_public_base_url_refuses_what_is_not_the_address_of_a_host(url):
    with pytest.raises(ValueError, match="Invalid public base URL"):
        Settings.normalize_public_base_url(url)


@pytest.mark.unit
@pytest.mark.parametrize(
    "url", ["https://user:pwd@pytre.example.com", "https://pytre.example.com/?a=1", "https://pytre.example.com/#top"]
)
def test_normalize_public_base_url_refuses_credentials_a_query_or_a_fragment(url):
    with pytest.raises(ValueError, match="credentials, a query or a fragment"):
        Settings.normalize_public_base_url(url)


@pytest.mark.unit
def test_save_writes_the_normalized_public_base_url(mock_kee, tmp_path):
    entries = _entries(mock_kee)
    settings = Settings(mock_kee)
    settings.queries_folder = tmp_path
    settings.public_base_url = " https://pytre.example.com/ "

    settings.save()

    assert settings.public_base_url == "https://pytre.example.com"
    assert entries["PUBLIC_BASE_URL"].username == "https://pytre.example.com"


@pytest.mark.unit
def test_save_refuses_an_invalid_public_base_url_before_changing_any_entry(mock_kee, tmp_path):
    """An entry changed in memory but not saved would be written by the next save of the database"""
    entries = _entries(mock_kee, username="before")
    settings = Settings(mock_kee)
    settings.queries_folder = tmp_path
    settings.public_base_url = "not an address"

    with pytest.raises(ValueError, match="Invalid public base URL"):
        settings.save()

    assert all(entry.username == "before" for entry in entries.values())
    assert not mock_kee.save_db.called


# ================================================================================
# Plain HTTP
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://pytre.example.com", True),
        ("HTTP://Pytre.example.com", True),
        ("http://10.0.0.5:8000", True),  # a private address still goes through the network
        ("http://localhost:8000", False),
        ("http://127.0.0.1:8000", False),
        ("http://127.5.5.5", False),
        ("http://[::1]:8000", False),
        ("https://pytre.example.com", False),
        ("", False),
    ],
)
def test_is_plain_http_address_is_true_for_http_to_another_machine_than_the_server(url, expected):
    assert Settings.is_plain_http_address(url) is expected


@pytest.mark.unit
def test_plain_http_is_refused_without_its_entry():
    """No entry in a database written before the setting: the server then refuses plain HTTP"""
    mock = Mock(is_ko=False, grp_settings=Mock())
    mock.db.find_entries = Mock(return_value=None)

    assert Settings(mock).plain_http_allowed is False


@pytest.mark.unit
@pytest.mark.parametrize(("allowed", "stored"), [(True, "true"), (False, "false")])
def test_save_writes_plain_http_allowed_and_load_reads_it_back(mock_kee, tmp_path, allowed, stored):
    entries = _entries(mock_kee)
    settings = Settings(mock_kee)
    settings.queries_folder = tmp_path
    settings.plain_http_allowed = allowed

    settings.save()

    assert entries["PLAIN_HTTP_ALLOWED"].username == stored
    assert Settings(mock_kee).plain_http_allowed is allowed


@pytest.mark.unit
def test_save_refuses_an_http_public_base_url_while_plain_http_is_refused_before_changing_any_entry(
    mock_kee, tmp_path
):
    entries = _entries(mock_kee, username="before")
    settings = Settings(mock_kee)
    settings.queries_folder = tmp_path
    settings.public_base_url = "http://pytre.example.com"
    settings.plain_http_allowed = False

    with pytest.raises(ValueError, match="must start with https://"):
        settings.save()

    assert all(entry.username == "before" for entry in entries.values())
    assert not mock_kee.save_db.called


@pytest.mark.unit
@pytest.mark.parametrize(
    ("public_base_url", "plain_http_allowed"),
    [
        ("http://pytre.example.com", True),
        ("http://localhost:8000", False),  # the server itself, which it never refuses
        ("https://pytre.example.com", False),
        ("", False),  # no SSO
    ],
)
def test_save_accepts_a_public_base_url_the_server_accepts_requests_at(
    mock_kee, tmp_path, public_base_url, plain_http_allowed
):
    entries = _entries(mock_kee)
    settings = Settings(mock_kee)
    settings.queries_folder = tmp_path
    settings.public_base_url = public_base_url
    settings.plain_http_allowed = plain_http_allowed

    settings.save()

    assert entries["PUBLIC_BASE_URL"].username == public_base_url


@pytest.mark.unit
def test_plain_http_allowed_and_the_public_base_url_survive_a_real_database(monkeypatch, tmp_path):
    """Against pykeepass itself: a mock entry accepts any value, a real one only text"""
    db_copy = tmp_path / "Pytre_test.db"
    shutil.copy(Path(__file__).parent.parent.parent / "resources" / "Pytre_test.db", db_copy)
    monkeypatch.setattr(kee_module, "KEE_FILE", db_copy)
    settings = Settings(Kee(password="password"))
    settings.plain_http_allowed = True
    settings.public_base_url = "http://pytre.example.com/"

    settings.save()

    reopened = Settings(Kee(password="password"))
    assert reopened.plain_http_allowed is True
    assert reopened.public_base_url == "http://pytre.example.com"
