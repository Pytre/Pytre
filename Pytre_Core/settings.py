import json
import logging
import secrets
from enum import Enum
from ipaddress import ip_address
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import urlsplit

from pykeepass.entry import Entry
from pykeepass.group import Group

from Pytre_Core.app_folders import get_install_folder
from Pytre_Core.i18n import N_, translatable_err
from Pytre_Core.kee import Kee
from Pytre_Core.utils import detect_encoding, log as _log, setup_standalone_logging

DEFAULT_QUERIES_FOLDER = get_install_folder() / "Queries"
DEFAULT_LOGS_FOLDER = get_install_folder() / "Logs"


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


class _KeepassEnum(Enum):
    """List of keepass entries for Settings.
    Name is the keepass entry title and value is its corresponding settings attribute."""

    QUERIES_FOLDER = "queries_folder"
    LOGS_ARE_ON = "logs_are_on"
    LOGS_FOLDER = "logs_folder"
    SETTINGS_VERSION = "settings_version"
    JWT_SECRET = "jwt_secret"
    PUBLIC_BASE_URL = "public_base_url"
    PLAIN_HTTP_ALLOWED = "plain_http_allowed"


class Settings:
    def __init__(self, kee: Kee):
        self.kee: Kee = kee
        self.kee_grp: Group | None = None

        self.settings_version: str = ""  # settings current version
        self.queries_folder: Path = DEFAULT_QUERIES_FOLDER  # queries folder
        self.logs_are_on: bool = False  # central logs flag
        self.logs_folder: Path = DEFAULT_LOGS_FOLDER  # folder for central logs

        self.jwt_secret: str = ""  # Pytre_Server JWT signature
        self.public_base_url: str = ""  # address the browsers reach the server at, base of the SSO redirect URL
        self.plain_http_allowed: bool = False  # the server refuses any request not over HTTPS but its own otherwise

        self.load()

    def open_db(self, reload: bool = False) -> bool:
        self.kee.open_db(reload)
        if self.kee.is_ko:
            return False
        self.kee_grp = self.kee.grp_settings
        return True

    def audit_fields(self) -> dict[str, Any]:
        """The settings the web administration can change, as the audit log follows them"""
        return {
            "queries_folder": str(self.queries_folder),
            "logs_are_on": self.logs_are_on,
            "logs_folder": str(self.logs_folder),
            "public_base_url": self.public_base_url,
            "plain_http_allowed": self.plain_http_allowed,
        }

    def load(self, reload: bool = False) -> None:
        if not self.open_db(reload=reload):
            log("Error, couldn't load settings: base failed to open", logging.ERROR)
            return

        for setting_item in _KeepassEnum:
            kee_title, attr_name = setting_item.name, setting_item.value

            info: Entry = self.kee.db.find_entries(title=kee_title, group=self.kee_grp, first=True)  # type: ignore
            if not info:
                continue

            value = info.username if info.username is not None else ""

            if setting_item in (_KeepassEnum.LOGS_ARE_ON, _KeepassEnum.PLAIN_HTTP_ALLOWED):
                value = value.lower() == "true"
            elif setting_item is _KeepassEnum.LOGS_FOLDER:
                value = Path(value) if value and Path(value).is_dir() else DEFAULT_LOGS_FOLDER
            elif setting_item is _KeepassEnum.QUERIES_FOLDER:
                value = Path(value) if value and Path(value).is_dir() else DEFAULT_QUERIES_FOLDER

            setattr(self, attr_name, value)

        if not self.jwt_secret:
            self.set_jwt_secret()

    def reload(self) -> None:
        self.load(reload=True)

    def set_jwt_secret(self) -> None:
        """Generate and persist a new jwt secret directly. Avoid save() so other fields are not changed, revalidated
        and rewritten. Only called when no previous jwt_secret exists."""
        kee_title = _KeepassEnum.JWT_SECRET.name

        self.jwt_secret = secrets.token_urlsafe(32)

        entry = self.kee.db.find_entries(title=kee_title, group=self.kee_grp, first=True)  # type: ignore
        if not isinstance(entry, Entry):
            entry = self.kee.db.add_entry(self.kee_grp, kee_title, username="", password="")  # type: ignore

        entry.username = self.jwt_secret

        try:
            self.kee.save_db()
        except OSError as e:
            # A read-only database must not prevent startup
            msg = f"JWT secret kept in memory only, it will change on next start. Tokens will need to be renewed: {e}"
            log(msg, logging.WARNING)

    def save(self) -> None:
        self.open_db()

        self._validate_all()  # before changing any entry: it would be written by the next save of the database

        assert self.kee.db is not None
        for setting_item in _KeepassEnum:
            kee_title, attr_name = setting_item.name, setting_item.value

            info = self.kee.db.find_entries(title=kee_title, group=self.kee_grp, first=True)
            if not isinstance(info, Entry):
                info = self.kee.db.add_entry(self.kee_grp, kee_title, username="", password="")

            value = getattr(self, attr_name)
            if setting_item in (_KeepassEnum.LOGS_ARE_ON, _KeepassEnum.PLAIN_HTTP_ALLOWED):
                value = "true" if value else "false"
            elif setting_item in (_KeepassEnum.QUERIES_FOLDER, _KeepassEnum.LOGS_FOLDER):
                value = PureWindowsPath(value).as_posix()  # always save path as posix for OSes compatibility

            info.username = str(value)

        self.kee.save_db()

    def _validate_all(self) -> None:
        """Checks every setting, the public base URL normalized on the way. Raises ValueError for the first invalid
        one."""

        self.public_base_url = self.normalize_public_base_url(self.public_base_url)
        if not self.plain_http_allowed and self.is_plain_http_address(self.public_base_url):
            raise ValueError("The public base URL must start with https:// with plain HTTP refused")

        self._validate_folder(self.queries_folder)
        if self.logs_are_on:
            self._validate_folder(self.logs_folder)

    def _validate_folder(self, folder: str | Path) -> bool:
        """if not valid raise a ValueError"""
        if not Path(folder).is_dir():
            raise translatable_err(ValueError, N_("The folder doesn't exist: '{folder}'"), folder=folder)

        return True

    def get_min_version(self, queries_folder: str | Path) -> tuple[str, str, bool]:
        """for query_folder return min version needed for application and settings and
        a bool to indicate if retrieving min version failed"""

        if not Path(queries_folder).is_dir():
            raise translatable_err(ValueError, N_("The folder doesn't exist: '{folder}'"), folder=queries_folder)

        retrieve_failed: bool = False

        file_src = Path(queries_folder) / "_version_min.json"
        if file_src.exists():
            encoding = detect_encoding(file_src)
            if not encoding:
                raise translatable_err(ValueError, N_("Unable to detect the encoding of: {file}"), file=file_src)

            json_dict: dict = {}
            with open(file_src, encoding=encoding) as f:
                json_dict = json.load(f)

            min_application = json_dict.get("application", "0.0.0")
            min_settings = json_dict.get("settings", "0")

            if min_application == "0.0.0":
                retrieve_failed = True
                log("Warning: a minimum version is required but couldn't be retrieved for application", logging.ERROR)
            if min_settings == "0":
                retrieve_failed = True
                log("Warning: a minimum version is required but couldn't be retrieved for settings", logging.ERROR)

            return min_application, min_settings, retrieve_failed

        log(f"No minimal version required for queries in {queries_folder}")
        return "0.0.0", "0", retrieve_failed

    def ctrl_version(self, curr_version: str, min_version: str) -> bool:
        """Compare current version vs version min and return True if it is greater or equal"""
        try:
            curr_nums = [int(i) for i in curr_version.split(".")]
            min_nums = [int(i) for i in min_version.split(".")]
        except ValueError:
            return True  # don't block on invalid format

        max_len = max(len(curr_nums), len(min_nums))
        curr_nums += [0] * (max_len - len(curr_nums))
        min_nums += [0] * (max_len - len(min_nums))

        return curr_nums >= min_nums

    @staticmethod
    def normalize_public_base_url(url: str) -> str:
        """`url` as stored: stripped, without a trailing slash. Empty is allowed: no SSO then. Raises ValueError
        unless it is the http(s) address of a host, e.g. https://pytre.example.com or https://example.com:8443/pytre,
        without credentials, query or fragment."""
        url = url.strip()
        if not url:
            return ""

        parts = urlsplit(url)
        try:
            port_ok = parts.port is None or parts.port > 0
        except ValueError:  # not a number, or out of range
            port_ok = False

        has_space = any(char.isspace() for char in url)

        if parts.scheme not in ("http", "https") or not parts.hostname or not port_ok or has_space:
            raise ValueError(f"Invalid public base URL, expected e.g. https://pytre.example.com: '{url}'")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError(f"The public base URL can't have credentials, a query or a fragment: '{url}'")

        return url.rstrip("/")

    @staticmethod
    def is_plain_http_address(url: str) -> bool:
        """True for an http:// address of another machine than the server itself (localhost, 127.0.0.1, ::1), which
        the server refuses unless plain HTTP is allowed. False for an https:// address, or an empty one."""
        parts = urlsplit(url)
        if parts.scheme.lower() != "http":
            return False

        host = parts.hostname or ""
        if host == "localhost":
            return False

        try:
            return not ip_address(host).is_loopback
        except ValueError:  # a host name
            return True


if __name__ == "__main__":
    setup_standalone_logging()

    kee = Kee()
    my_settings = Settings(kee)

    try:
        min_app, min_settings, retrieve_failed = my_settings.get_min_version(my_settings.queries_folder)
    except ValueError as e:
        log(f"Version check skipped: {e}")
        min_app, min_settings, retrieve_failed = "0.0.0", "0", True

    print(f"Minimum Application version: {min_app}")
    print(f"Minimum Settings version: {min_settings}")
    print(f"Settings version used: {my_settings.settings_version}")

    print(f"{'=' * 50}\nSettings / General settings\n{'=' * 50}")
    for setting_item in _KeepassEnum:
        print(f"- {setting_item.name}: {getattr(my_settings, setting_item.value)}")
