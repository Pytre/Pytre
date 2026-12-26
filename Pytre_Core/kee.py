import logging
from enum import Enum
from pathlib import Path
from typing import cast

from pykeepass import PyKeePass
from pykeepass.exceptions import CredentialsError
from pykeepass.group import Group

from Pytre_Core.app_folders import get_install_folder, get_resources_folder
from Pytre_Core.credentials import crypted_file_pwd_change, crypted_file_pwd_get
from Pytre_Core.i18n import N_, make_translatable, translatable_err
from Pytre_Core.utils import log as _log

KEE_FILE: Path = get_install_folder() / "Pytre.db"
BLANK_FILE: str = "blank.db"  # in resources folder
BLANK_PWD: str = "password"  # password for blank db


class KeeGroup(Enum):
    """Names of the KeePass groups, stored in the database"""

    SETTINGS = "Paramètres"
    SERVERS = "Serveurs"
    USERS = "Utilisateurs"
    OIDC = "OidcProviders"


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


class DbNotOpenedError(RuntimeError):
    """An action needing the settings database while it isn't opened"""

    def __init__(self) -> None:
        msgid = N_("The settings database isn't opened")
        super().__init__(msgid)
        make_translatable(self, msgid)


class Kee:
    def __init__(self, password: str = ""):
        """`password` also serves, instead of `BLANK_PWD`, to create a new database if needed.
        Without `password` it is read from the encrypted key file, which then records the password changes
        (hybrid client). With `password` (server: from the keyring) the key file is never used."""

        self._init_password: str = password or BLANK_PWD  # will be used to create db if it doesn't exist
        self._uses_key_file: bool = not password

        self.file: str | Path = KEE_FILE
        self.password: str = password
        self.db: PyKeePass | None = None
        self.is_open: bool = False
        self.is_ko: bool = False
        self.access_count: int = 0

        self.grp_settings: Group | None = None
        self.grp_servers: Group | None = None
        self.grp_users: Group | None = None
        self.grp_oidc: Group | None = None
        self._tree: object | None = None  # tree the groups were found in, see _find_groups()

        if not self.password:
            self.password = self.pwd_get()
        if not self.is_open and not self.is_ko:
            self.open_db()

    def open_db(self, reload: bool = False):
        if not self.is_open:
            try:
                self.db = PyKeePass(self.file, password=self.password)
            except FileNotFoundError:
                log(f"Settings database not found: '{self.file}'", logging.WARNING)
                self.create_db(password=self._init_password)
            except CredentialsError:
                self.is_ko = True
                log("Failed to access settings database: invalid password.", logging.ERROR)
                return

            self.is_open = True
            self.access_count += 1
            log(f"Database opened, access count: {self.access_count}", logging.DEBUG)
        elif reload and self.db is not None:
            self.db.reload()
            self.access_count += 1
            log(f"Database reloaded, access count: {self.access_count}", logging.DEBUG)

        if self.db is None or self.db.tree is not self._tree:
            self._find_groups()

    def save_db(self, discard_on_failure: bool = True) -> None:
        """Raises OSError if write failed. Unsaved changes are discarded unless `discard_on_failure` is False."""
        if self.db is None:
            raise DbNotOpenedError()

        try:
            self.db.save()
        except OSError as save_err:
            msg = N_("Failed to save the settings database '{file}', check write access: {error}")
            error = translatable_err(OSError, msg, file=self.file, error=save_err)
            log(error, logging.ERROR)

            if discard_on_failure:
                try:
                    self.open_db(reload=True)
                except Exception as reload_err:
                    log(f"Failed to reload settings database: {reload_err}", logging.ERROR)

            raise error from save_err

    def create_db(self, password: str = BLANK_PWD):
        self.is_ko = True

        log("Creating new settings database...")

        self.db = PyKeePass(get_resources_folder() / BLANK_FILE, password=BLANK_PWD)
        self.db.filename = self.file
        self.pwd_change(password, True)

        log("New settings database created. Update parameters and change its password via admin menu.")

        self.is_ko = False

    def pwd_try(self, password: str) -> bool:
        """Tries to open the database with `password`, if it works it becomes the current one"""
        try:
            self.db = PyKeePass(self.file, password=password)
            self.pwd_change(password, True)
            self.is_ko = False
            log("Database access restored.")
            return True
        except CredentialsError:
            pass

        return False

    def pwd_get(self) -> str:
        pwd = crypted_file_pwd_get()
        return pwd

    def pwd_change(self, new_password: str, force_save: bool = False) -> None:
        """Saves the database encrypted with `new_password`, then records it in the key file - in
        that order, so the key file never holds a password the database isn't encrypted with.
        Does nothing if the password is unchanged, unless `force_save` is True.
        Raises RuntimeError if the database can't be saved, the previous password is then kept."""

        if self.db is None:
            raise DbNotOpenedError()

        if not force_save and new_password == self.password:
            return

        previous_password, previous_db_password = self.password, self.db.password
        self.password, self.db.password = new_password, new_password

        try:
            self.save_db(discard_on_failure=False)  # no discard, reloading before reverting password would fail
        except OSError as e:
            self.password, self.db.password = previous_password, previous_db_password
            msg = N_("Failed to save the settings database with its new password")
            raise translatable_err(RuntimeError, msg) from e

        if self._uses_key_file:
            crypted_file_pwd_change(new_password)

    def _find_groups(self) -> None:
        """Finds the groups, created if missing. Kept until the tree is replaced (opening, reload, another database):
        finding a group searches the whole tree."""
        if self.db is None:
            raise ValueError("Can't retrieve the groups without an opened database.")

        self.grp_settings = self._get_group(KeeGroup.SETTINGS.value)
        self.grp_servers = self._get_group(KeeGroup.SERVERS.value)
        self.grp_users = self._get_group(KeeGroup.USERS.value)
        self.grp_oidc = self._get_group(KeeGroup.OIDC.value)

        self._tree = self.db.tree

    def _get_group(self, name: str) -> Group:
        """Return database group. If it doesn't exist it will be created."""

        if self.db is None:
            raise ValueError("Can't retrieve a group without an opened database.")

        group = cast(Group | None, self.db.find_groups(name=name, first=True))
        if not group:
            group = self.db.add_group(self.db.root_group, name)

        return group
