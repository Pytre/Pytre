"""
Tests for Pytre/kee.py

REGRESSION TESTS:
- Kee initialized as singleton with lazy initialization
- Database access error handling
"""

import shutil

import pytest
from pathlib import Path
from unittest.mock import Mock, patch, MagicMock

from pykeepass.group import Group

import Pytre_Core.kee as kee_module
from Pytre_Core.app_folders import get_resources_folder
from Pytre_Core.kee import Kee, KEE_FILE, BLANK_FILE, BLANK_PWD


# ================================================================================
# Fixtures
# ================================================================================


@pytest.fixture
def mock_pykeepass():
    """Mock PyKeePass database"""
    mock_db = Mock()
    mock_db.root_group = Mock(spec=Group)
    mock_db.root_group.name = "settings"
    mock_db.filename = ""
    mock_db.password = ""
    mock_db.save = Mock()
    mock_db.reload = Mock()
    mock_db.find_groups = Mock(return_value=None)
    mock_db.add_group = Mock()
    mock_db.add_entry = Mock()
    return mock_db


@pytest.fixture
def mock_credentials():
    """Mock credentials functions - yields the crypted_file_pwd_change mock (key file writes)"""
    with (
        patch("Pytre_Core.kee.crypted_file_pwd_get", return_value="test_password"),
        patch("Pytre_Core.kee.crypted_file_pwd_change") as mock_pwd_change,
    ):
        yield mock_pwd_change


# ================================================================================
# REGRESSION TESTS - Singleton Initialization
# ================================================================================


@pytest.mark.regression
def test_kee_instances_are_independent():
    """
    Kee no longer uses the singleton pattern (removed, see AppContext refactor).

    Multiple calls to Kee() must return distinct, independent instances.
    """
    with patch("Pytre_Core.kee.PyKeePass"), patch("Pytre_Core.kee.crypted_file_pwd_get", return_value="test"):
        kee1 = Kee()
        kee2 = Kee()

        assert kee1 is not kee2


@pytest.mark.regression
def test_kee_lazy_initialization():
    """
    Regression test: Kee should initialize in __init__

    Database should be opened automatically during instantiation.
    """

    with (
        patch("Pytre_Core.kee.PyKeePass") as MockPyKeePass,
        patch("Pytre_Core.kee.crypted_file_pwd_get", return_value="test"),
    ):
        mock_db = Mock()
        mock_db.find_groups = Mock(return_value=None)
        MockPyKeePass.return_value = mock_db

        kee = Kee()

        # Verify: PyKeePass was called during init
        assert MockPyKeePass.called
        assert kee.is_open is True
        assert kee.access_count == 1


# ================================================================================
# Database Open Functionality
# ================================================================================


@pytest.mark.unit
def test_open_db_opens_existing_database(mock_pykeepass, mock_credentials):
    """_open_db should open existing database successfully"""

    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass):
        kee = Kee(password="test_password")

        assert kee.is_open is True
        assert kee.is_ko is False
        assert kee.access_count == 1


@pytest.mark.unit
@pytest.mark.skip(reason="Requires complex mocking of database creation flow")
def test_open_db_creates_database_if_missing(mock_pykeepass, mock_credentials):
    """_open_db should create new database if file not found"""
    from pykeepass.exceptions import CredentialsError

    with patch("Pytre_Core.kee.PyKeePass") as MockPyKeePass:
        # First call raises FileNotFoundError, second call succeeds
        MockPyKeePass.side_effect = [FileNotFoundError, mock_pykeepass]

        with patch.object(Kee, "create_db") as mock_create_db:
            kee = Kee(password="test_password")

            # Verify: create_db was called
            assert mock_create_db.called


@pytest.mark.unit
def test_init_pwd_defaults_to_blank_pwd_when_password_empty(mock_pykeepass, mock_credentials):
    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass):
        kee = Kee(password="")

        assert kee._init_password == BLANK_PWD


@pytest.mark.unit
def test_init_pwd_uses_given_password_when_provided(mock_pykeepass, mock_credentials):
    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass):
        kee = Kee(password="custom-master-key")

        assert kee._init_password == "custom-master-key"


@pytest.mark.unit
def test_open_db_creates_database_with_password_from_init(mock_credentials):
    """_open_db() must create a new database using the password Kee() was constructed with, not
    always BLANK_PWD - otherwise a server-provided master password would never match what
    actually protects a freshly created database."""
    with patch("Pytre_Core.kee.PyKeePass", side_effect=FileNotFoundError):
        with patch.object(Kee, "create_db") as mock_create_db:
            with pytest.raises(ValueError):  # create_db is mocked out, self.db stays None
                Kee(password="custom-master-key")

    mock_create_db.assert_called_once_with(password="custom-master-key")


@pytest.mark.unit
def test_open_db_handles_credentials_error(mock_pykeepass, mock_credentials):
    """_open_db should handle invalid password gracefully"""
    from pykeepass.exceptions import CredentialsError

    with patch("Pytre_Core.kee.PyKeePass") as MockPyKeePass:
        # Raise credentials error
        MockPyKeePass.side_effect = CredentialsError

        with patch.object(Kee, "pwd_try") as mock_pwd_try:
            kee = Kee(password="wrong_password")

        # Verify: Database failed to open, without retrying other passwords on its own
        assert kee.is_ko is True
        assert kee.is_open is False
        mock_pwd_try.assert_not_called()


@pytest.mark.unit
def test_open_db_reload_reloads_database(mock_pykeepass, mock_credentials):
    """_open_db with reload=True should reload database"""

    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass):
        kee = Kee(password="test_password")

        initial_count = kee.access_count

        # Reload
        kee.open_db(reload=True)

        # Verify: reload was called and count incremented
        assert mock_pykeepass.reload.called
        assert kee.access_count == initial_count + 1


# ================================================================================
# Group Finding Functionality
# ================================================================================


@pytest.mark.unit
def test_open_db_finds_groups(mock_pykeepass, mock_credentials):
    """_open_db should find and set group references"""

    mock_settings_grp = Mock()
    mock_servers_grp = Mock()
    mock_users_grp = Mock()
    mock_oidc_grp = Mock()

    def mock_find_groups(name, first):
        if name == "Paramètres":
            return mock_settings_grp
        elif name == "Serveurs":
            return mock_servers_grp
        elif name == "Utilisateurs":
            return mock_users_grp
        elif name == "OidcProviders":
            return mock_oidc_grp
        return None

    mock_pykeepass.find_groups = mock_find_groups

    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass):
        kee = Kee(password="test_password")

        # Verify: Groups were found
        assert kee.grp_settings == mock_settings_grp
        assert kee.grp_servers == mock_servers_grp
        assert kee.grp_users == mock_users_grp
        assert kee.grp_oidc == mock_oidc_grp


# ================================================================================
# Save Functionality
# ================================================================================


@pytest.mark.unit
def test_save_db_saves_successfully(mock_pykeepass, mock_credentials):
    """save_db should save database successfully"""

    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass):
        kee = Kee(password="test_password")

        kee.save_db()

        assert mock_pykeepass.save.called
        assert not mock_pykeepass.reload.called


@pytest.mark.unit
@pytest.mark.parametrize("error", [PermissionError("denied"), FileNotFoundError("Pytre.tmp"), OSError("disk full")])
def test_save_db_raises_a_clear_oserror_and_discards_unsaved_changes(mock_pykeepass, mock_credentials, error):
    """FileNotFoundError is what pykeepass ends up raising for a read-only folder: its cleanup of a
    temporary file that was never created fails, hiding the original PermissionError."""
    mock_pykeepass.save.side_effect = error

    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass):
        kee = Kee(password="test_password")

        with pytest.raises(OSError, match="check write access") as exc_info:
            kee.save_db()

    assert str(kee.file) in str(exc_info.value)
    assert exc_info.value.__cause__ is error
    mock_pykeepass.reload.assert_called_once()


@pytest.mark.unit
def test_save_db_keeps_changes_when_asked_not_to_discard_them(mock_pykeepass, mock_credentials):
    mock_pykeepass.save.side_effect = PermissionError("denied")

    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass):
        kee = Kee(password="test_password")

        with pytest.raises(OSError, match="check write access"):
            kee.save_db(discard_on_failure=False)

    assert not mock_pykeepass.reload.called


@pytest.mark.unit
def test_save_db_failure_is_not_hidden_by_a_failing_reload(mock_pykeepass, mock_credentials):
    mock_pykeepass.save.side_effect = PermissionError("denied")
    mock_pykeepass.reload.side_effect = ValueError("unreadable database")

    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass):
        kee = Kee(password="test_password")

        with pytest.raises(OSError, match="check write access"):
            kee.save_db()


# ================================================================================
# Create Database Functionality
# ================================================================================


@pytest.mark.unit
def test_create_db_opens_blank_template_and_redirects_filename(mock_pykeepass, mock_credentials):
    """create_db should open the bundled blank template (with BLANK_PWD) and retarget it to
    save at the real database path - it no longer seeds any default groups/entries/folder
    itself, that's now handled lazily by open_db()/_get_group()."""

    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass) as MockPyKeePass:
        kee = Kee(password="test_password")
        MockPyKeePass.reset_mock()

        kee.create_db(password="new_password")

        # Verify: opened the blank template with BLANK_PWD, not the target password
        MockPyKeePass.assert_called_once_with(get_resources_folder() / BLANK_FILE, password=BLANK_PWD)

        # Verify: save target redirected to the real database file
        assert mock_pykeepass.filename == kee.file

        # Verify: no default groups/entries/folder created directly by create_db anymore
        assert not mock_pykeepass.add_group.called
        assert not mock_pykeepass.add_entry.called


@pytest.mark.unit
def test_create_db_toggles_is_ko_during_creation(mock_pykeepass, mock_credentials):
    """create_db should clear is_ko once creation succeeds"""

    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass):
        kee = Kee(password="test_password")

        kee.create_db(password="new_password")

        assert kee.is_ko is False


# ================================================================================
# Group Lookup Functionality
# ================================================================================


@pytest.mark.unit
def test_get_group_returns_existing_group(mock_pykeepass, mock_credentials):
    """_get_group should return the group as-is if it already exists"""

    existing_grp = Mock()
    mock_pykeepass.find_groups = Mock(return_value=existing_grp)

    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass):
        kee = Kee(password="test_password")

        group = kee._get_group("Paramètres")

        assert group is existing_grp
        assert not mock_pykeepass.add_group.called


@pytest.mark.unit
def test_get_group_creates_missing_group(mock_pykeepass, mock_credentials):
    """_get_group should create the group under root_group if it doesn't exist yet"""

    mock_pykeepass.find_groups = Mock(return_value=None)
    new_grp = Mock()
    mock_pykeepass.add_group = Mock(return_value=new_grp)

    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass):
        kee = Kee(password="test_password")
        mock_pykeepass.add_group.reset_mock()

        group = kee._get_group("Utilisateurs")

        mock_pykeepass.add_group.assert_called_once_with(mock_pykeepass.root_group, "Utilisateurs")
        assert group is new_grp


@pytest.mark.unit
def test_get_group_raises_if_database_not_open(mock_pykeepass, mock_credentials):
    """_get_group should raise ValueError rather than operate on a None database"""

    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass):
        kee = Kee(password="test_password")
        kee.db = None

        with pytest.raises(ValueError):
            kee._get_group("Paramètres")


@pytest.mark.unit
def test_open_db_creates_all_default_groups_on_a_fresh_database(mock_credentials):
    """open_db (called from __init__) should lazily create the 4 standard groups via
    _get_group() when they don't exist yet - this is what replaces the old eager
    _create_db_set_default() group creation."""

    mock_db = Mock()
    mock_db.root_group = Mock(spec=Group)
    mock_db.find_groups = Mock(return_value=None)
    mock_db.add_group = Mock(side_effect=lambda root, name: Mock())

    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_db):
        Kee(password="test_password")

        created_names = [call.args[1] for call in mock_db.add_group.call_args_list]
        assert created_names == ["Paramètres", "Serveurs", "Utilisateurs", "OidcProviders"]


# ================================================================================
# Password Management Functionality
# ================================================================================


@pytest.mark.unit
def test_pwd_try_opens_the_database_and_keeps_the_password(mock_pykeepass, mock_credentials):
    from pykeepass.exceptions import CredentialsError

    with patch("Pytre_Core.kee.PyKeePass") as MockPyKeePass:
        MockPyKeePass.side_effect = [CredentialsError, mock_pykeepass]  # stored password fails, given one works
        kee = Kee()
        assert kee.is_ko is True

        result = kee.pwd_try("correct")

    assert result is True
    assert kee.is_ko is False
    assert kee.password == "correct"
    assert mock_pykeepass.save.called
    mock_credentials.assert_called_once_with("correct")  # recorded in the key file


@pytest.mark.unit
def test_pwd_try_returns_false_on_wrong_password(mock_pykeepass, mock_credentials):
    from pykeepass.exceptions import CredentialsError

    with patch("Pytre_Core.kee.PyKeePass") as MockPyKeePass:
        MockPyKeePass.side_effect = [mock_pykeepass, CredentialsError]
        kee = Kee(password="test_password")

        result = kee.pwd_try("wrong")

    assert result is False
    assert kee.password == "test_password"
    mock_credentials.assert_not_called()


@pytest.mark.unit
def test_pwd_get_retrieves_password(mock_credentials):
    """pwd_get should retrieve password from encrypted file"""

    with patch("Pytre_Core.kee.PyKeePass"):
        kee = Kee()

        pwd = kee.pwd_get()

        # Verify: Password retrieved
        assert pwd == "test_password"


@pytest.mark.unit
def test_pwd_change_saves_the_database_then_records_the_key_file(mock_pykeepass, mock_credentials):
    """Without force_save, an actual change must still be saved - and before the key file is written,
    so the key file never holds a password the database isn't encrypted with"""
    calls = []
    mock_pykeepass.save.side_effect = lambda: calls.append("save_db")
    mock_credentials.side_effect = lambda pwd: calls.append(f"key_file:{pwd}")

    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass):
        kee = Kee()  # password read from the key file

        kee.pwd_change("new_password")

    assert kee.password == "new_password"
    assert mock_pykeepass.password == "new_password"
    assert calls == ["save_db", "key_file:new_password"]


@pytest.mark.unit
def test_pwd_change_with_given_password_never_writes_the_key_file(mock_pykeepass, mock_credentials):
    """Server: the master password comes from the keyring, the key file is never used"""
    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass):
        kee = Kee(password="old_password")

        kee.pwd_change("new_password")

    assert kee.password == "new_password"
    assert mock_pykeepass.save.called
    mock_credentials.assert_not_called()


@pytest.mark.unit
def test_pwd_change_keeps_previous_password_if_save_fails(mock_pykeepass, mock_credentials):
    mock_pykeepass.save.side_effect = PermissionError

    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass):
        kee = Kee()
        mock_pykeepass.password = "test_password"

        with pytest.raises(RuntimeError, match="Failed to save"):
            kee.pwd_change("new_password")

    assert kee.password == "test_password"
    assert mock_pykeepass.password == "test_password"
    assert not mock_pykeepass.reload.called  # would use the new password on a file still using the previous one
    mock_credentials.assert_not_called()


@pytest.mark.unit
def test_create_db_with_given_password_never_writes_the_key_file(mock_pykeepass, mock_credentials):
    with patch("Pytre_Core.kee.PyKeePass", side_effect=[FileNotFoundError, mock_pykeepass]):
        kee = Kee(password="master")

    assert kee.password == "master"
    assert mock_pykeepass.password == "master"
    assert mock_pykeepass.save.called
    mock_credentials.assert_not_called()


@pytest.mark.unit
def test_create_db_without_password_records_it_in_the_key_file(mock_pykeepass, mock_credentials):
    """Hybrid client --init-hybrid: the new database password is recorded in the key file"""
    with (
        patch("Pytre_Core.kee.crypted_file_pwd_get", return_value=""),
        patch("Pytre_Core.kee.PyKeePass", side_effect=[FileNotFoundError, mock_pykeepass]),
    ):
        kee = Kee()

    assert kee.password == BLANK_PWD
    assert mock_pykeepass.save.called
    mock_credentials.assert_called_once_with(BLANK_PWD)


@pytest.mark.unit
def test_pwd_change_does_nothing_if_same_password(mock_pykeepass, mock_credentials):
    """pwd_change should do nothing if password unchanged"""

    with (
        patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass),
        patch("Pytre_Core.kee.crypted_file_pwd_change") as mock_pwd_change,
    ):
        kee = Kee(password="test_password")

        kee.pwd_change("test_password")

        assert kee.password == "test_password"
        assert not mock_pykeepass.save.called


@pytest.mark.unit
def test_pwd_change_rekeys_and_saves_even_if_password_looks_unchanged_when_forced(
    mock_pykeepass, mock_credentials
):
    """Regression: create_db() opens the blank template (real password BLANK_PWD) then calls
    pwd_change(target_password, force_save=True) - self.password may already equal
    target_password at that point (e.g. an explicit master key passed to Kee()), even though
    self.db itself is still keyed with BLANK_PWD. force_save=True must not let the "password
    looks unchanged" shortcut skip the actual rekey/save - otherwise the freshly created
    database silently stays protected by BLANK_PWD instead of the intended password."""

    with patch("Pytre_Core.kee.PyKeePass", return_value=mock_pykeepass):
        kee = Kee(password="mysecret")

        # self.password already equals the value we're about to pass to pwd_change - simulates
        # the create_db() situation where this coincidence must not be mistaken for a no-op
        assert kee.password == "mysecret"
        mock_pykeepass.password = "password"  # what the db is actually keyed with right now

        kee.pwd_change("mysecret", force_save=True)

        assert mock_pykeepass.password == "mysecret"
        assert mock_pykeepass.save.called


@pytest.mark.unit
def test_blank_template_ships_with_the_resources():
    assert (get_resources_folder() / BLANK_FILE).is_file()


# ================================================================================
# Groups found once per tree (real KeePass database)
# ================================================================================

TEST_DB_PATH = Path(__file__).parent.parent.parent / "resources" / "Pytre_test.db"
TEST_DB_PASSWORD = "password"


@pytest.fixture
def real_kee(monkeypatch, tmp_path) -> Kee:
    """Kee over a per-test copy of the test KeePass database"""
    db_copy = tmp_path / "Pytre_test.db"
    shutil.copy(TEST_DB_PATH, db_copy)
    monkeypatch.setattr(kee_module, "KEE_FILE", db_copy)
    return Kee(password=TEST_DB_PASSWORD)


def _count_find_groups(monkeypatch, kee: Kee) -> list[str]:
    """Names of the groups kee.db is asked for from now on"""
    assert kee.db is not None
    asked: list[str] = []
    find_groups = kee.db.find_groups

    def counting_find_groups(**kwargs):
        asked.append(kwargs["name"])
        return find_groups(**kwargs)

    monkeypatch.setattr(kee.db, "find_groups", counting_find_groups)
    return asked


def _groups(kee: Kee) -> tuple:
    return kee.grp_settings, kee.grp_servers, kee.grp_users, kee.grp_oidc


def _is_in_db(kee: Kee, group) -> bool:
    """Whether an entry added to `group` is in kee.db: a group of a previous tree isn't"""
    assert kee.db is not None
    entry = kee.db.add_entry(group, "probe", "probe_user", "")
    return kee.db.find_entries(uuid=entry.uuid, first=True) is not None


@pytest.mark.unit
def test_open_db_finds_the_groups_only_once_per_tree(monkeypatch, real_kee):
    """Finding a group searches the whole tree: open_db() is called before every lookup of a user"""
    groups = _groups(real_kee)
    asked = _count_find_groups(monkeypatch, real_kee)

    real_kee.open_db()
    real_kee.open_db()

    assert asked == []
    assert all(after is before for after, before in zip(_groups(real_kee), groups))


@pytest.mark.unit
def test_open_db_finds_the_groups_again_after_a_reload(monkeypatch, real_kee):
    groups = _groups(real_kee)
    asked = _count_find_groups(monkeypatch, real_kee)

    real_kee.open_db(reload=True)

    assert sorted(asked) == sorted(group.value for group in kee_module.KeeGroup)
    assert all(after is not before for after, before in zip(_groups(real_kee), groups))
    assert _is_in_db(real_kee, real_kee.grp_users)


@pytest.mark.unit
def test_open_db_finds_the_groups_of_the_database_pwd_try_opened(real_kee):
    """pwd_try() replaces the database: the groups of the previous one must not be kept"""
    previous_users_group = real_kee.grp_users

    assert real_kee.pwd_try(TEST_DB_PASSWORD)
    real_kee.open_db()

    assert real_kee.grp_users is not previous_users_group
    assert _is_in_db(real_kee, real_kee.grp_users)


@pytest.mark.unit
def test_open_db_finds_the_groups_of_a_newly_created_database(monkeypatch, tmp_path):
    monkeypatch.setattr(kee_module, "KEE_FILE", tmp_path / "missing.db")

    kee = Kee(password="new_password")

    assert all(group is not None for group in _groups(kee))
    assert _is_in_db(kee, kee.grp_users)
