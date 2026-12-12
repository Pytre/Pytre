from __future__ import annotations

import csv
import io
import json
import logging
import os
import secrets
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, ClassVar
from uuid import UUID
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHash, VerifyMismatchError
from pykeepass.entry import Entry
from pykeepass.group import Group

from Pytre_Core.kee import Kee
from Pytre_Core.utils import detect_encoding, log as _log, secret_fingerprint, setup_standalone_logging


_HASHER = PasswordHasher()
_DUMMY_HASH = _HASHER.hash(secrets.token_urlsafe(32))


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


@dataclass
class OidcLink:
    issuer: str
    sub: str
    refresh_token: str = ""
    last_verified: datetime | None = None

    def to_dict(self, for_export: bool = False) -> dict[str, str]:
        """Only include issuer and sub if `for_export` is True"""
        if for_export:
            return {"issuer": self.issuer, "sub": self.sub}

        return {
            "issuer": self.issuer,
            "sub": self.sub,
            "refresh_token": self.refresh_token,
            "last_verified": self.last_verified.isoformat() if self.last_verified else "",
        }

    @classmethod
    def from_dict(cls, data: dict[str, str]) -> OidcLink:
        return OidcLink(
            issuer=data.get("issuer", ""),
            sub=data.get("sub", ""),
            refresh_token=data.get("refresh_token", ""),
            last_verified=datetime.fromisoformat(d) if (d := data.get("last_verified")) else None,
        )


class _CsvStatus(Enum):
    REQUIRED = "required"
    PASSWORD = "password"
    OPTIONAL = "optional"
    EXCLUDED = "excluded"


class _DbKind(Enum):
    NATIVE = "native"  # entry property / attribute
    CUSTOM = "custom"  # entry custom property
    TAGS = "tags"  # entry tags


class UserField(Enum):
    """Registry of User's predefined KeePass storage fields - single source of truth for where each one
    lives (db_kind/db_key), and for CSV whether they are included and CSV col name (csv_status/csv_header).
    Dynamic custom fields (attribs_cust) aren't part of this registry - they have no fixed
    identity."""

    ID = (_CsvStatus.REQUIRED, "id", _DbKind.NATIVE, "username")
    DISPLAY_NAME = (_CsvStatus.REQUIRED, "display name", _DbKind.NATIVE, "title")
    ADMIN = (_CsvStatus.REQUIRED, "admin", _DbKind.CUSTOM, "superuser")
    GROUPS = (_CsvStatus.REQUIRED, "groups", _DbKind.TAGS, "")

    NO_ALL_GROUP = (_CsvStatus.OPTIONAL, "no all group", _DbKind.CUSTOM, "no_all_group")
    AUTH_TYPE = (_CsvStatus.OPTIONAL, "auth", _DbKind.CUSTOM, "auth_type")
    OIDC_LINK = (_CsvStatus.OPTIONAL, "oidc link", _DbKind.CUSTOM, "oidc_link")
    SSO_LOGIN = (_CsvStatus.OPTIONAL, "sso login", _DbKind.CUSTOM, "sso_login")

    PWD = (_CsvStatus.PASSWORD, "password", _DbKind.NATIVE, "password")
    PWD_HASH = (_CsvStatus.PASSWORD, "password hash", _DbKind.NATIVE, "password")
    PWD_CHANGED_AT = (_CsvStatus.EXCLUDED, "", _DbKind.CUSTOM, "password_changed_at")  # set via password_hash setter

    def __init__(self, csv_status: _CsvStatus, csv_header: str, db_kind: _DbKind, db_key: str):
        self.csv_status: _CsvStatus = csv_status
        self.csv_header: str = csv_header
        self.db_kind: _DbKind = db_kind
        self.db_key: str = db_key

    @property
    def label(self) -> str:
        """Human-readable header label for csv_export() - "oidc link" -> "Oidc Link"."""
        return self.csv_header.title()

    @classmethod
    def custom_keys(cls) -> frozenset[str]:
        """Storage keys of the CUSTOM-kind columns - used to tell predefined custom
        properties apart from genuinely dynamic ones (attribs_cust)."""
        return frozenset(c.db_key for c in cls if c.db_kind is _DbKind.CUSTOM and c.db_key)

    @classmethod
    def reserved_keys(cls) -> frozenset[str]:
        """All predefined storage keys (native and custom) - used to guard a dynamic custom
        attribute name against colliding with an internal field."""
        return frozenset(f.db_key for f in cls if f.db_key)


class Users:
    def __init__(self, kee: Kee):
        self.kee: Kee = kee
        self.kee_grp: Group | None = None
        self.kee_servers_grp: Group | None = None

        self.groups: set[str] = set()
        self.attribs_cust: list[str] = list()  # attributes not predefined
        self._by_username: tuple[Group, dict[str, list[Entry]]] | None = None  # see _entries_by_username()

        self.get_all_groups()

    def open_db(self, reload: bool = False) -> bool:
        self.kee.open_db(reload)
        if self.kee.is_ko:
            return False
        self.kee_grp = self.kee.grp_users
        self.kee_servers_grp = self.kee.grp_servers
        return True

    # ------------------------------------------------------------------------------------------
    # reading the users, their groups and custom attributes
    # ------------------------------------------------------------------------------------------
    def users_admin_exists(self, reload: bool = False) -> bool:
        if self.kee_grp is None:
            raise ValueError("No KeePass group selected, cannot detect if admin exists")

        self.open_db(reload)

        admin_exists = False

        u_entry: Entry | None = None
        for u_entry in self.kee_grp.entries:
            if u_entry.get_custom_property(UserField.ADMIN.db_key) == "true":
                admin_exists = True
                break

        return admin_exists

    def get_all_users(self, reload: bool = True) -> list[User]:
        if self.kee_grp is None:
            raise ValueError("No KeePass group selected, cannot get all users")

        self.open_db(reload)

        u_list: list[User] = []
        attribs_set: set[str] = set()
        for entry in self.kee_grp.entries:
            u_list.append(User(self, entry=entry))
            attribs_set.update(self._get_cust_attribs_list(entry))

        self.attribs_cust = sorted(attribs_set)

        return u_list

    def get_all_groups(self, reload: bool = False) -> set:
        self.open_db(reload)

        if self.kee_grp is None or self.kee_servers_grp is None:
            return set()

        self.groups = set()
        for entry in self.kee_grp.entries + self.kee_servers_grp.entries:
            tags = set(map(lambda val: val.lower().strip(), entry.tags)) if entry.tags else []
            self.groups.update(tags) if tags else None

        return self.groups

    def get_cust_attribs_list(self, reload: bool = False) -> list[str]:
        """Updates and return attribs_cust with not predefined attributes"""

        if self.kee_grp is None:
            raise ValueError("No KeePass group selected, cannot get custom attribs list")

        self.open_db(reload)

        attribs_set: set[str] = set()

        # retrieve set of custom entry from all entries
        for u_entry in self.kee_grp.entries:
            attribs_set.update(self._get_cust_attribs_list(u_entry))

        # create sorted list from set to update custom attributes
        self.attribs_cust = sorted(attribs_set)

        return self.attribs_cust

    def _get_cust_attribs_list(self, entry: Entry) -> set[str]:
        """return not predefined attributes"""

        attribs_set: set[str] = set()
        predefined_custom_keys = UserField.custom_keys()

        for property in entry.custom_properties:
            if property not in predefined_custom_keys:
                attribs_set.add(property)

        return attribs_set

    # ------------------------------------------------------------------------------------------
    # adding or removing groups and custom attributes on several users
    # ------------------------------------------------------------------------------------------
    def users_add_groups(self, user_uuids: list[str] | tuple[str, ...], groups: list[str]):
        if self.kee_grp is None:
            raise ValueError("No KeePass group selected, cannot add users groups")

        self.open_db()

        save: bool = False

        groups_to_add = [group for group in groups if not group == "all"]
        for uuid in user_uuids:
            user = self.find_user_by_uuid(uuid)
            if user is None:
                continue

            new_groups = list(set(user.groups + groups_to_add))
            if not set(new_groups) == set(user.groups):
                user.groups = new_groups
                user.save(save_db=False)  # update db without committing changes
                save = True

        if save:
            self.kee.save_db()  # commit db changes to disk

    def users_remove_groups(self, user_uuids: list[str] | tuple[str, ...], groups: list[str]):
        if self.kee_grp is None:
            raise ValueError("No KeePass group selected, cannot remove users groups")

        self.open_db()

        save: bool = False

        for uuid in user_uuids:
            user = self.find_user_by_uuid(uuid)
            if user is None:
                continue

            new_groups: list[str] = [g for g in user.groups if g not in groups]
            if not set(new_groups) == set(user.groups):
                user.groups = new_groups
                user.save(save_db=False)  # update db without committing changes
                save = True

        if save:
            self.kee.save_db()  # commit db changes to disk

    def modify_custom_attribs(self, fields: list[str], new_value: str | None = None):
        """
        Modify custom fields for all users
        Args:
            fields (list[str]): List of custom field names to modify or create.
            new_value (str, optional): None set to an empty string if the field doesn't exist.
        """

        if self.kee_grp is None:
            raise ValueError("No KeePass group selected, cannot modify custom attribs")

        self.open_db()

        save: bool = False

        u_entry: Entry | None = None
        for u_entry in self.kee_grp.entries:
            for field in fields:
                if field not in u_entry.custom_properties:
                    u_entry.set_custom_property(field, new_value or "")
                    save = True
                elif new_value is not None and u_entry.get_custom_property(field) != new_value:
                    u_entry.set_custom_property(field, new_value)
                    save = True

        if save:
            self.kee.save_db()

        self.attribs_cust = list(set(self.attribs_cust + fields))

    def remove_custom_attribs(self, fields: list[str]):
        if self.kee_grp is None:
            raise ValueError("No KeePass group selected, cannot remove custom attribs")

        self.open_db()

        save: bool = False
        u_entry: Entry | None = None
        for u_entry in self.kee_grp.entries:
            for field in fields:
                if field in u_entry.custom_properties:
                    u_entry.delete_custom_property(field)
                    save = True

        if save:
            self.kee.save_db()

        self.attribs_cust = [attr for attr in self.attribs_cust if attr not in fields]

    # ------------------------------------------------------------------------------------------
    # CSV import and export
    # ------------------------------------------------------------------------------------------
    def csv_import(self, filepath: Path | str, delimiter: str = ";", quotechar: str = '"') -> bool:
        if self.kee_grp is None:
            raise ValueError("No KeePass group selected, cannot import users")

        if not (delimiter) or len(delimiter) != 1 or delimiter == quotechar:
            raise ValueError(f"Delimiter must be a single character and different from quote character ({quotechar})")
        if not (quotechar) or len(quotechar) != 1:
            raise ValueError("Quote character must be a single character")
        if not Path(filepath).exists():
            raise FileNotFoundError(f"File to import users does not exist : {filepath}")

        self.open_db(True)
        if self.kee.db is None:
            raise RuntimeError("Database not opened, can't import csv")

        # define expected columns
        cols_std = [c.csv_header for c in UserField if c.csv_status is _CsvStatus.REQUIRED]
        cols_pwd = [c for c in UserField if c.csv_status is _CsvStatus.PASSWORD]
        cols_cust = {col: col.lower() for col in self.get_cust_attribs_list()}
        cols_required = cols_std + list(cols_cust.values())

        # identify file encoding
        encoding = detect_encoding(filepath)
        if not encoding:
            raise ValueError(f"Unable to detect encoding for: {filepath}")

        # process import file
        with open(filepath, mode="r", encoding=encoding) as csv_file:
            csv_reader = csv.DictReader(csv_file, delimiter=delimiter, quotechar=quotechar)

            # csv fieldnames standardization
            csv_reader.fieldnames = [header.strip().lower() for header in csv_reader.fieldnames or []]

            # legacy header for display name, accepted on import only
            display_header = UserField.DISPLAY_NAME.csv_header
            if display_header not in csv_reader.fieldnames and "description" in csv_reader.fieldnames:
                csv_reader.fieldnames = [display_header if h == "description" else h for h in csv_reader.fieldnames]

            # check for missing columns
            missing_cols = [col for col in cols_required if col not in csv_reader.fieldnames]
            if missing_cols:
                raise ValueError(f"Missing columns in file to import : {', '.join(missing_cols)}")

            # control that there is not both a password and a password_hash
            cols_pwd_in_csv = [c for c in cols_pwd if c.csv_header in csv_reader.fieldnames]
            creds_in_csv = [c for c in cols_pwd_in_csv if c.db_kind is _DbKind.NATIVE]
            if len(creds_in_csv) > 1:
                raise ValueError("Import file can't have both a password and a password_hash column")

            # process rows
            for row_num, row in enumerate(csv_reader, start=2):
                # a row whose cells don't match the header is malformed (missing or unquoted delimiter)
                if None in row or None in row.values():
                    msg = f"Row {row_num} ignored: its number of values doesn't match the header's"
                    log(msg, logging.WARNING)
                    continue

                username = row[UserField.ID.csv_header].strip()
                if not username:
                    log(f"Row {row_num} ignored: id is missing", logging.WARNING)
                    continue

                # create or retrieve db entry, an entry created by an earlier row of the file included
                u_entry = self.find_entry_by_username(username)
                if u_entry is None:
                    u_entry = self.kee.db.add_entry(self.kee_grp, "", username, "")
                    self._index_new_entry(u_entry)
                elif u_entry.username != username:
                    u_entry.username = username

                # update standard and optional infos
                u_entry.title = row.get(UserField.DISPLAY_NAME.csv_header, "").strip()

                for user_field in (UserField.ADMIN, UserField.NO_ALL_GROUP):
                    declared = (row.get(user_field.csv_header) or "").strip()
                    if declared:
                        is_set = declared == "1"
                        u_entry.set_custom_property(user_field.db_key, "true" if is_set else "false")

                # update authentification type
                auth_field = UserField.AUTH_TYPE
                declared = (row.get(auth_field.csv_header) or "").strip()
                current = u_entry.get_custom_property(auth_field.db_key)
                if declared:
                    auth_type = AuthType.from_value(declared)
                    if auth_type is None:
                        log(f"Auth type on row {row_num} ignored: value '{declared}' is not valid", logging.WARNING)
                        auth_type = None if current else AuthType.NONE
                elif not current:
                    auth_type = AuthType.NONE
                else:
                    auth_type = None  # no value: the saved value is kept

                if auth_type:
                    u_entry.set_custom_property(auth_field.db_key, auth_type.value)

                # update oidc link
                oidc_field = UserField.OIDC_LINK
                if oidc_field.csv_header in row:
                    saved_link = load_oidc_link(u_entry.get_custom_property(oidc_field.db_key) or "")
                    loaded_link = load_oidc_link(row[oidc_field.csv_header].strip() or "")

                    new_link: dict | str = ""
                    if not loaded_link:
                        new_link = ""
                    elif not saved_link or loaded_link.issuer != saved_link.issuer:
                        new_link = OidcLink(loaded_link.issuer, loaded_link.sub).to_dict()
                    elif loaded_link.sub != "" and loaded_link.sub != saved_link.sub:
                        new_link = OidcLink(loaded_link.issuer, loaded_link.sub).to_dict()

                    if new_link:
                        u_entry.set_custom_property(oidc_field.db_key, json.dumps(new_link), protect=True)

                # update SSO login
                sso_login_field = UserField.SSO_LOGIN
                current = u_entry.get_custom_property(sso_login_field.db_key)
                is_oidc = u_entry.get_custom_property(UserField.AUTH_TYPE.db_key) == AuthType.OIDC.value
                declared = (row.get(sso_login_field.csv_header) or "").strip()
                if declared:
                    sso_login = declared
                elif is_oidc and not current:
                    sso_login = username  # an OIDC account should always have one
                else:
                    sso_login = ""  # no value: the saved value is kept

                if sso_login:
                    link = load_oidc_link(u_entry.get_custom_property(UserField.OIDC_LINK.db_key) or "")
                    issuer = link.issuer if link else None
                    owner = self.find_user_by_sso_login(sso_login, issuer=issuer, exclude_uuid=str(u_entry.uuid))
                    if owner:
                        msg = f"SSO login on row {row_num} ignored: already used by '{owner.username}'"
                        log(msg, logging.WARNING)
                    else:
                        u_entry.set_custom_property(sso_login_field.db_key, sso_login)

                # update password related infos
                for col in cols_pwd_in_csv:
                    value = row[col.csv_header].strip()
                    if not value == "":  # avoid overwriting password for an existing user when no value
                        u_entry.password = value if col is UserField.PWD_HASH else hash_password(value)

                # update groups using csv.reader to parse imported string
                grp_authorized = row[UserField.GROUPS.csv_header].strip()
                if grp_authorized:
                    grp_reader = csv.reader([grp_authorized], delimiter=delimiter, quotechar=quotechar)
                    u_entry.tags = [grp.strip() for grp in next(grp_reader) if grp.strip().lower() not in ["all", ""]]
                    # replace forbidden keepass caracters (colon and semi colon)
                    u_entry.tags = [grp.replace(",", "_").replace(";", "_") for grp in u_entry.tags]
                else:
                    u_entry.tags = []

                # update custom infos
                for prop, csv_header in cols_cust.items():
                    if csv_header in row:
                        u_entry.set_custom_property(prop, row[csv_header].strip())

            # commit changes
            self.kee.save_db()

            return True

    def csv_export(
        self, filepath: Path | str, delimiter: str = ";", overwrite: bool = False, with_hashes: bool = False
    ) -> bool:
        quotechar = '"'

        if self.kee_grp is None:
            raise ValueError("No KeePass group selected, cannot export users")

        if not delimiter or len(delimiter) != 1 or delimiter == quotechar:
            raise ValueError(f"Delimiter must be a single character and different from quote character ({quotechar})")
        if Path(filepath).exists() and not overwrite:
            raise FileExistsError(f"File to export users already exists and overwrite is set to False : {filepath}")

        # Determine which attr to saves
        attr_std = [c for c in UserField if c.csv_status is _CsvStatus.REQUIRED]
        attr_optional = [c for c in UserField if c.csv_status is _CsvStatus.OPTIONAL]
        attr_cust = self.get_cust_attribs_list()

        if with_hashes:
            attr_optional.append(UserField.PWD_HASH)

        attr_to_export = attr_std + attr_optional + attr_cust

        # Create and add header row to rows
        header = [attr.label if isinstance(attr, UserField) else attr for attr in attr_to_export]
        rows = [header]

        # Start to construct rows list which will be saved to file
        self.open_db(True)
        u_entry: Entry | None
        for u_entry in self.kee_grp.entries:
            row = []

            # Convert groups list to string using csv.writer (avoid problem for caracters similar to delimiter)
            tags = [tag for tag in u_entry.tags or [] if str(tag).lower() != "all"]
            if tags:
                output = io.StringIO()
                grp_writer = csv.writer(output, delimiter=delimiter, quotechar=quotechar, quoting=csv.QUOTE_MINIMAL)
                grp_writer.writerow(tags)
                return_size = len(grp_writer.dialect.lineterminator)
                group = output.getvalue()[:-return_size]  # suppression du retour à la ligne
            else:
                group = ""

            # Retrieve values and append them to current row
            for attr in attr_to_export:
                if attr is UserField.GROUPS:
                    value = group
                elif attr in (UserField.ADMIN, UserField.NO_ALL_GROUP):
                    value = u_entry.get_custom_property(attr.db_key) or ""
                    value = 1 if value.lower() == "true" else 0
                elif isinstance(attr, UserField) and attr.db_kind is _DbKind.NATIVE:
                    assert attr.db_key is not None
                    value = getattr(u_entry, attr.db_key) or ""
                elif attr is UserField.OIDC_LINK:
                    link = load_oidc_link(u_entry.get_custom_property(attr.db_key) or "")
                    value = json.dumps(link.to_dict(for_export=True)) if link else ""
                elif isinstance(attr, UserField):  # db_kind == "custom"
                    value = u_entry.get_custom_property(attr.db_key)
                else:
                    value = u_entry.get_custom_property(attr)  # dynamic custom attribute (plain string)

                value = value if value is not None else ""

                row.append(value)

            rows.append(row)

        with open(filepath, mode="w", encoding="utf-8-sig", newline="") as csv_file:
            csv_writer = csv.writer(csv_file, delimiter=delimiter, quotechar=quotechar, quoting=csv.QUOTE_MINIMAL)
            csv_writer.writerows(rows)

        return True

    # ------------------------------------------------------------------------------------------
    # index of the entries by username, used by find_entry_by_username()
    # ------------------------------------------------------------------------------------------
    def _entries_by_username(self) -> dict[str, list[Entry]]:
        """Entries of the users group by upper-cased username, in the group's order: looking a user up at every
        request mustn't go through every entry. Built again once the group is another one (tree reloaded or
        replaced) or after _reset_username_index()."""
        if self.kee_grp is None:
            raise ValueError("No KeePass group selected, cannot build entries by username")

        index = self._by_username
        if index is None or index[0] is not self.kee_grp:
            entries: dict[str, list[Entry]] = {}

            for entry in self.kee_grp.entries:
                if entry.username:
                    entries.setdefault(entry.username.upper(), []).append(entry)

            index = (self.kee_grp, entries)
            self._by_username = index  # at once: another thread sees previous index or this one

        return index[1]

    def _index_new_entry(self, entry: Entry) -> None:
        """Adds `entry`, just created with its username, to the index if it's built: otherwise it's built from the
        group, `entry` included"""
        index = self._by_username
        if index is not None and index[0] is self.kee_grp and entry.username:
            index[1].setdefault(entry.username.upper(), []).append(entry)

    def _reset_username_index(self) -> None:
        """To call once an entry is renamed or deleted: the index is built again at the next lookup"""
        self._by_username = None

    # ------------------------------------------------------------------------------------------
    # finding users by username, uuid, SSO login or OIDC link
    # ------------------------------------------------------------------------------------------
    def find_entry_by_username(self, username: str, exclude_uuid: str = "") -> Entry | None:
        if self.kee_grp is None:
            raise ValueError("No KeePass group selected, cannot find user entry by username")

        for entry in self._entries_by_username().get(username.upper(), []):
            if not exclude_uuid or str(entry.uuid) != exclude_uuid:
                return entry

        return None

    def find_user_by_uuid(self, uuid: str) -> User | None:
        if self.kee.db is None:
            raise RuntimeError("Database not opened, can't find user by uuid")
        entry = self.kee.db.find_entries(uuid=UUID(uuid), first=True)
        return User(self, entry=entry) if entry and isinstance(entry, Entry) else None

    def find_user_by_sso_login(self, sso_login: str, issuer: str | None = None, exclude_uuid: str = "") -> User | None:
        """The OIDC user declaring `sso_login` (case ignored) whose provider overlaps `issuer`: the same one, or
        either of them being any provider (no OIDC link, or `issuer` None)"""

        if self.kee.db is None:
            raise RuntimeError("Database not opened, can't find user by SSO login")
        if self.kee_grp is None:
            raise ValueError("No KeePass group selected, cannot find user by SSO login")

        wanted = sso_login.strip().casefold()
        if not wanted:
            return None

        for entry in self.kee_grp.entries:
            if str(entry.uuid) == exclude_uuid:
                continue
            if entry.get_custom_property(UserField.AUTH_TYPE.db_key) != AuthType.OIDC.value:
                continue
            if wanted != (entry.get_custom_property(UserField.SSO_LOGIN.db_key) or "").strip().casefold():
                continue

            link = load_oidc_link(entry.get_custom_property(UserField.OIDC_LINK.db_key) or "")
            if issuer is None or link is None or link.issuer == issuer:
                return User(self, entry=entry)

        return None

    def find_user_by_oidc_link(self, issuer: str, sub: str) -> User | None:
        if self.kee_grp is None:
            raise ValueError("No KeePass group selected, cannot find user from oidc link")

        db_key = UserField.OIDC_LINK.db_key
        for entry in self.kee_grp.entries:
            link = load_oidc_link(entry.get_custom_property(db_key) or "")
            if link is not None and link.issuer == issuer and link.sub == sub:
                return User(self, entry=entry)

        return None

    def find_users_by_oidc_issuer(self, issuer: str) -> list[User]:
        """Users whose OIDC link is with `issuer`"""
        if self.kee_grp is None:
            raise ValueError("No KeePass group selected, cannot find users from oidc issuer")

        db_key = UserField.OIDC_LINK.db_key
        users: list[User] = []
        for entry in self.kee_grp.entries:
            link = load_oidc_link(entry.get_custom_property(db_key) or "")
            if link is not None and link.issuer == issuer:
                users.append(User(self, entry=entry))

        return users

    # ------------------------------------------------------------------------------------------
    # moving the users of an SSO provider to another issuer
    # ------------------------------------------------------------------------------------------
    def replace_oidc_issuer(self, old_issuer: str, new_issuer: str | None) -> int:
        """Moves the OIDC links with `old_issuer` to `new_issuer`, keeping their sub - the refresh token and last
        verification are reset, they were issued by the old issuer. With `new_issuer` None the links are removed.
        Saves the database once. Returns the number of users changed."""
        users = self.find_users_by_oidc_issuer(old_issuer) if old_issuer else []
        for user in users:
            assert user.oidc_link is not None
            user.oidc_link = OidcLink(new_issuer, user.oidc_link.sub) if new_issuer else None
            user.save(save_db=False)

        if users:
            self.kee.save_db()

        return len(users)

    def check_oidc_issuer_move(self, old_issuer: str, new_issuer: str) -> None:
        """Raises ValueError if moving the OIDC links of `old_issuer` to `new_issuer` would give two accounts of
        the same provider the same SSO login - checked before anything is changed"""
        moved = self.find_users_by_oidc_issuer(old_issuer) if old_issuer else []
        moved_uuids = {user.uuid for user in moved}
        for user in moved:
            if user.auth_type is not AuthType.OIDC or not user.sso_login:
                continue
            owner = self.find_user_by_sso_login(user.sso_login, issuer=new_issuer, exclude_uuid=user.uuid)
            if owner and owner.uuid not in moved_uuids:
                raise ValueError(
                    f"SSO login '{user.sso_login}' of '{user.username}' is already used by "
                    f"'{owner.username}' with this issuer"
                )

    # ------------------------------------------------------------------------------------------
    # account of the session running the app
    # ------------------------------------------------------------------------------------------
    @staticmethod
    def get_current_username() -> str:
        """Account of the session running the app, prefixed by its DNS domain if any, e.g. corp.example.com\\name.
        Asked to the system, never to the environment vars as they can be set to anything before the app starts."""
        if sys.platform != "win32":
            import pwd  # not on Windows

            return pwd.getpwuid(os.getuid()).pw_name
        else:
            # DNS domain\name of a domain account, name alone of a local account, as the security token of the process
            # tells Windows - the token was set when the session opened, the user can't change it
            import ctypes  # Windows only for WinDLL
            from ctypes import wintypes

            # domain account: GetUserNameExW(NameDnsDomain), failing for a local account which has no DNS domain
            name_dns_domain = 12  # EXTENDED_NAME_FORMAT
            secur32 = ctypes.WinDLL("secur32", use_last_error=True)
            size = wintypes.ULONG(0)
            secur32.GetUserNameExW(name_dns_domain, None, ctypes.byref(size))  # sets the size needed
            if size.value:
                buffer = ctypes.create_unicode_buffer(size.value)
                if secur32.GetUserNameExW(name_dns_domain, buffer, ctypes.byref(size)):
                    return buffer.value

            # local account: GetUserNameW
            advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
            size = wintypes.DWORD(0)
            advapi32.GetUserNameW(None, ctypes.byref(size))  # sets the size needed
            buffer = ctypes.create_unicode_buffer(size.value)
            if not advapi32.GetUserNameW(buffer, ctypes.byref(size)):
                raise OSError(ctypes.get_last_error(), "The account of the session couldn't be read")
            return buffer.value

    # ------------------------------------------------------------------------------------------
    # snapshot for the audit log
    # ------------------------------------------------------------------------------------------
    def audit_snapshot(self) -> dict[str, dict[str, Any]]:
        """uuid -> User.audit_fields() of every user, to find the ones a bulk action changed"""
        return {user.uuid: user.audit_fields() for user in self.get_all_users(reload=False)}


class AuthType(Enum):
    """Authentication types to identify how to interpret User.password_hash."""

    NONE = "none"
    LOCAL = "local"
    BASIC = "basic"
    OIDC = "oidc"

    def __str__(self):
        return "OIDC" if self is AuthType.OIDC else self.value.title()

    @classmethod
    def from_value(cls, value: str) -> AuthType | None:
        """Return AuthType from value - case insensitive. On invalid value return None"""
        return next((auth for auth in AuthType if value.lower() == auth.value.lower()), None)


class User:
    AUDIT_SECRETS: ClassVar[tuple[str, ...]] = ("password",)  # audit fields only telling if a secret changed

    def __init__(self, users: Users | None, username: str = "", entry: Entry | None = None, detect_user: bool = True):
        """If no `username`, no `entry` and if `detect_user` is False then no loading from keepass db occurs.
        Without `users` (no users database) the user is authorized, without any right, and can't be saved."""

        self.users: Users | None = users

        self.uuid: str = ""
        self.username: str = ""  # user_id (KeePass username, CSV id)
        self._pwd_hash: str = ""
        self._pwd_changed_at: datetime | None = None
        self.auth_type: AuthType = AuthType.NONE
        self.oidc_link: OidcLink | None = None
        self.sso_login: str = ""  # claim value linking an OIDC account at its first SSO login

        self.exists: bool = False
        self.is_authorized: bool = False

        self.display_name: str = ""
        self.admin: bool = False
        self.groups: list[str] = ["all"]  # by default user belongs to "all" group
        self.no_all_group: bool = False
        self.attribs_cust: dict[str, str] = {}  # dict of attributes not predefined

        if entry:
            self._load_from_entry(entry)
        elif username or detect_user:
            self.username = username if username else Users.get_current_username()
            if self.users is None:
                self.is_authorized = True
            else:
                self.load()

    @property
    def password_hash(self) -> str:
        """On change `password_changed_at` is also automatically changed so it stays in sync
        (used server-side to invalidate JWTs issued before this change)."""
        return self._pwd_hash

    @password_hash.setter
    def password_hash(self, password_hash: str):
        """Sets a new password hash and records when it changed so `password_changed_at`
        can't get out of sync (used server-side to invalidate JWTs issued before this change).
        A no-op reassignment (same value) leaves `password_changed_at` untouched."""
        if password_hash == self._pwd_hash:
            return

        self._pwd_hash = password_hash

        changed_at = datetime.now(timezone.utc)
        self._pwd_changed_at = changed_at.replace(microsecond=0)  # match JWT "iat" encoding as integer epoch second

    @property
    def password_changed_at(self) -> datetime | None:
        """Can't be changed  - it is automatically set when changing `password_hash` so it stays in sync
        (used server-side to invalidate JWTs issued before this change)."""
        return self._pwd_changed_at

    @property
    def sso_linked(self) -> bool:
        """Linked to an identity provider account, then found by its sub at every SSO login"""
        return self.oidc_link is not None and bool(self.oidc_link.sub)

    def sso_unlink(self) -> None:
        """Forgets the identity provider account, its refresh token included so the account's current sessions
        can't be renewed, but keeps the assigned provider: the next SSO login links it again through sso_login.
        Not saved."""
        if self.oidc_link is not None:
            self.oidc_link = OidcLink(self.oidc_link.issuer, sub="")

    def user_info(self, attr: str) -> str:
        """Returns an attribute value exposed to a SQL query's USER_INFO(...)"""

        if attr in ("username", "display_name", "admin"):  # allowed predefined info
            return getattr(self, attr, "")

        return self.attribs_cust.get(attr, "")  # or custom info

    def audit_fields(self) -> dict[str, Any]:
        """The fields of the user the audit log follows. Those in AUDIT_SECRETS hold a fingerprint of a secret,
        never the secret itself (see secret_fingerprint): only their change is logged. A custom attribute is left
        out while empty."""
        fields = {
            "username": self.username,
            "display_name": self.display_name,
            "admin": self.admin,
            "auth_type": str(self.auth_type),
            "password": secret_fingerprint(self.password_hash),
            "groups": set(self.groups) - {"all"},  # membership of "all" is no_all_group's
            "no_all_group": self.no_all_group,
            "sso_login": self.sso_login,
            "oidc_link": self.oidc_link.to_dict(for_export=True) if self.oidc_link else None,
        }
        fields.update({f"attribute.{name}": value for name, value in sorted(self.attribs_cust.items()) if value})
        return fields

    def to_dict(self) -> dict:
        attribs = {
            "uuid": self.uuid,
            "id": self.username,
            "auth_type": self.auth_type.name,
            "sso_login": self.sso_login,
            "password_changed_at": self.password_changed_at or "",
            "exist_in_settings": self.exists,
            "is_authorized": self.is_authorized,
            "display_name": self.display_name,
            "superuser": self.admin,
            "no_all_group": self.no_all_group,
            "grp_authorized": self.groups,
        }

        for key, val in self.attribs_cust.items():
            attribs[key] = val

        return attribs

    def __repr__(self) -> str:
        return str(self.to_dict())

    def __str__(self) -> str:
        return str(self.to_dict())

    def load(self) -> None:
        if self.users is None or not self.users.open_db():
            return

        u_entry: Entry | None = self.users.find_entry_by_username(self.username)
        if u_entry:
            self._load_from_entry(u_entry)

    def _load_from_entry(self, u_entry: Entry) -> bool:
        if not u_entry:
            return False

        self.exists = True
        self.is_authorized = True

        # set attributes from keepass entry property / custom_property
        self.uuid = str(u_entry.uuid)
        self.username = str(u_entry.username)
        self._pwd_hash = str(u_entry.password or "")
        self.display_name = str(u_entry.title or "")
        for property in u_entry.custom_properties:
            value = u_entry.get_custom_property(property)
            value = value if value else ""

            if property == UserField.ADMIN.db_key:
                self.admin = True if value and value.lower() == "true" else False
            elif property == UserField.NO_ALL_GROUP.db_key:
                self.no_all_group = True if value and value.lower() == "true" else False
            elif property == UserField.AUTH_TYPE.db_key:
                auth_type = AuthType.from_value(value)
                if auth_type is None:
                    err_msg = f"Unknown AuthType '{value}' for user '{self.username}', defaulting to NONE"
                    log(err_msg, logging.WARNING)
                self.auth_type = auth_type or AuthType.NONE
            elif property == UserField.PWD_CHANGED_AT.db_key:
                try:
                    self._pwd_changed_at = datetime.fromisoformat(value) if value else None
                except ValueError:
                    self._pwd_changed_at = None
            elif property == UserField.OIDC_LINK.db_key:
                self.oidc_link = load_oidc_link(value)
            elif property == UserField.SSO_LOGIN.db_key:
                self.sso_login = value
            else:
                self.attribs_cust[property] = value

        # Retrieve groups from keepass entry tags
        groups = {str(tag).lower().strip() for tag in u_entry.tags or []} - {"all"}
        if not self.no_all_group:
            groups.add("all")
        self.groups = sorted(groups)

        return True

    def save(self, save_db: bool = True) -> None:
        """Updates the user's entry in memory. If `save_db` is False then save_db() is not called -
        the caller is responsible for persisting the change."""

        if self.users is None:
            raise RuntimeError("No users database, cannot save user")

        if self.users.kee_grp is None:
            raise ValueError("No KeePass group selected, cannot save user")

        if not self.username or self.username == "":
            raise ValueError("User must have an Id / Username")

        if self.auth_type not in AuthType:
            raise ValueError(f"User can't have an unknown auth type: {self.auth_type.value}")

        self.users.open_db(save_db)  # batching (save_db=False) shouldn't reload to avoid discarding earlier changes
        if self.users.kee.db is None:
            raise RuntimeError("Database not opened, can't save it")

        # control username is not already used
        owner = self.users.find_entry_by_username(self.username, exclude_uuid=self.uuid)
        if owner:
            raise ValueError(f"Id '{self.username}' is already used")

        # control that the SSO login is not already used
        if self.auth_type is AuthType.OIDC:
            self.sso_login = self.sso_login.strip() or self.username
            issuer = self.oidc_link.issuer if self.oidc_link else None
            owner = self.users.find_user_by_sso_login(self.sso_login, issuer=issuer, exclude_uuid=self.uuid)
            if owner:
                raise ValueError(f"SSO login '{self.sso_login}' is already used by '{owner.username}'")

        # Get existing entry or create a new one
        u_entry = self.users.kee.db.find_entries(uuid=UUID(self.uuid), first=True) if self.uuid else None
        if not u_entry:
            u_entry = self.users.kee.db.add_entry(self.users.kee_grp, "", "", "")
            self.uuid = str(u_entry.uuid)
        elif not isinstance(u_entry, Entry):
            raise TypeError("Unexpected type from find_entries() with first=True")

        # Update entry
        renamed = (u_entry.username or "").upper() != self.username.upper()  # a new entry has no username yet
        u_entry.username = self.username
        if renamed:
            self.users._reset_username_index()

        u_entry.password = self._pwd_hash
        u_entry.title = self.display_name

        admin_val = "true" if self.admin else "false"
        no_all_group_val = "true" if self.no_all_group else "false"
        pwd_changed_at_val = self._pwd_changed_at.isoformat() if self._pwd_changed_at else ""
        oidc_link = json.dumps(self.oidc_link.to_dict()) if self.oidc_link else ""

        u_entry.set_custom_property(UserField.ADMIN.db_key, admin_val)
        u_entry.set_custom_property(UserField.NO_ALL_GROUP.db_key, no_all_group_val)
        u_entry.set_custom_property(UserField.AUTH_TYPE.db_key, self.auth_type.value)
        u_entry.set_custom_property(UserField.PWD_CHANGED_AT.db_key, pwd_changed_at_val)
        u_entry.set_custom_property(UserField.OIDC_LINK.db_key, oidc_link, protect=True)
        u_entry.set_custom_property(UserField.SSO_LOGIN.db_key, self.sso_login)

        for attr, val in self.attribs_cust.items():
            u_entry.set_custom_property(attr, val)

        # Sanitize grp, keepass tags forbid colon and semi colon
        u_entry.tags = [grp.replace(",", "_").replace(";", "_") for grp in self.groups if not grp == "all"]

        if save_db:
            self.users.kee.save_db()
        self.users.get_all_groups(reload=False)

        self.exists = True
        self.is_authorized = True

    def delete(self) -> None:
        if self.users is None:
            raise RuntimeError("No users database, cannot delete user")

        self.users.open_db()
        if self.users.kee.db is None:
            raise RuntimeError("Database not opened, can't delete user")

        u_entry = self.users.kee.db.find_entries(uuid=UUID(self.uuid), first=True)
        if u_entry is None:
            raise LookupError("User not found")
        elif not isinstance(u_entry, Entry):
            raise TypeError("Unexpected type from find_entries() with first=True")

        u_entry.delete()
        self.users._reset_username_index()
        self.users.kee.save_db()

    def export_infos_for_remote(self) -> dict:
        """Export infos needed to correctly deserialize queries from a remote."""
        return {
            "username": self.username,
            "display_name": self.display_name,
            "admin": self.admin,
            "attribs_cust": self.attribs_cust,
        }

    @classmethod
    def create_from_remote_infos(cls, users: Users | None, data: dict) -> User:
        """Create a user from a remote's infos - Used to deserialize its queries."""
        user = User(users, detect_user=False)
        user.username = data.get("username", "")
        user.display_name = data.get("display_name", "")
        user.admin = data.get("admin", False)
        user.attribs_cust = data.get("attribs_cust", {})

        return user


def get_dummy_hash() -> str:
    """Generate Precomputed hash to be used as a default hash so an unknown user login takes
    the same time to be rejected as a known one (prevent account enumeration via response timing)"""
    return _DUMMY_HASH


def hash_password(password: str) -> str:
    return _HASHER.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """If `password_hash` is an empty string then Use a default hash so an unknown user login takes
    the same time to be rejected as a known one (prevent account enumeration via response timing)"""
    hash_to_use = password_hash or get_dummy_hash()
    try:
        return _HASHER.verify(hash_to_use, password)
    except VerifyMismatchError, InvalidHash:
        return False


def load_oidc_link(json_dumps: str) -> OidcLink | None:
    """Load an OidcLink dict from a json.dumps()."""

    if json_dumps.strip() == "":
        return

    try:
        json_loads = json.loads(json_dumps.strip())
    except ValueError:
        return

    if not isinstance(json_loads, dict):
        return

    try:
        oidc_link = OidcLink.from_dict(json_loads)
    except ValueError, AttributeError, TypeError:
        err_msg = f"OIDC link load error from '{json_loads}'"
        log(err_msg, logging.WARNING)
        return

    return oidc_link if oidc_link.issuer else None


if __name__ == "__main__":
    setup_standalone_logging()

    kee = Kee()
    users = Users(kee)
    user = User(users)

    print(f"{'=' * 50}\nSettings / Utilisateur courant\n{'=' * 50}")
    for key, val in user.to_dict().items():
        print(f"- {key}: {val}")

    print(f"Groups list : {users.groups}")
