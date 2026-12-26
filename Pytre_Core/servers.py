import csv
import io
import logging
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, ClassVar
from uuid import UUID

from pykeepass.entry import Entry
from pykeepass.group import Group

from Pytre_Core.i18n import N_, make_translatable, translatable_err
from Pytre_Core.kee import DbNotOpenedError, Kee
from Pytre_Core.utils import detect_encoding, log as _log, secret_fingerprint

DEFAULT_PORT = "1433"  # port, as a string not an int, of a server that has none
DEFAULT_MAX_CONCURRENCY = 30  # see Server.max_concurrency


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


class NoServersGroupError(ValueError):
    """An action on the servers while their group of the settings database isn't known"""

    def __init__(self) -> None:
        msgid = N_("The group of servers couldn't be found in the settings database")
        super().__init__(msgid)
        make_translatable(self, msgid)


class _DbKind(Enum):
    NATIVE = "native"  # entry property / attribute
    CUSTOM = "custom"  # entry custom property
    TAGS = "tags"  # entry tags


class ServerField(Enum):
    """Registry of Server's predefined KeePass storage fields - single source of truth for where each one
    lives (db_kind/db_key), and for CSV which CSV col name is used (csv_header)."""

    ID = ("id", _DbKind.NATIVE, "title")
    DESCRIPTION = ("description", _DbKind.NATIVE, "notes")
    TYPE = ("type", _DbKind.CUSTOM, "type")
    USER = ("user", _DbKind.NATIVE, "username")
    PWD = ("password", _DbKind.NATIVE, "password")
    CHARSET = ("charset", _DbKind.CUSTOM, "charset")
    DATABASE = ("database", _DbKind.CUSTOM, "database")
    HOST = ("host", _DbKind.CUSTOM, "host")
    PORT = ("port", _DbKind.CUSTOM, "port")
    SERVER = ("server", _DbKind.CUSTOM, "server")
    LOGIN_TIMEOUT = ("login_timeout", _DbKind.CUSTOM, "login_timeout")
    TIMEOUT = ("timeout", _DbKind.CUSTOM, "timeout")
    MAX_CONCURRENCY = ("max_concurrency", _DbKind.CUSTOM, "max_concurrency")
    TRUST_CERTIFICATE = ("trust_certificate", _DbKind.CUSTOM, "trust_server_certificate")
    GROUPS = ("grp_authorized", _DbKind.TAGS, "")

    def __init__(self, csv_header: str, db_kind: _DbKind, db_key: str):
        self.csv_header: str = csv_header
        self.db_kind: _DbKind = db_kind
        self.db_key: str = db_key

    @property
    def label(self) -> str:
        """Human-readable header label for csv_export()."""
        return self.csv_header.title()

    @property
    def csv_optional(self) -> bool:
        """Whether an imported CSV file may lack this column: the value is then left unchanged. Columns added after
        the first CSV files were written, so these files can still be imported."""
        return self in (ServerField.MAX_CONCURRENCY, ServerField.TRUST_CERTIFICATE)


@dataclass(frozen=True, slots=True)
class ServerTarget:
    """Where and how a server is connected to: its type, host, port and instance, and whether its certificate is
    trusted without being checked. Two targets are equal when the stored password would go to the same place, the same
    way: values are normalized, hosts and instances are compared case-insensitively."""

    type: str
    host: str
    port: str
    server: str
    trusts_certificate: bool

    @classmethod
    def of(cls, type: str, host: str, port: str | int, server: str, trusts_certificate: bool) -> ServerTarget:
        return cls(
            (type.strip() or ServerType.mssql.name).lower(),
            host.strip().lower(),
            str(port).strip() or DEFAULT_PORT,
            server.strip().lower(),
            trusts_certificate,
        )


class Servers:
    def __init__(self, kee: Kee):
        self.kee: Kee = kee
        self.kee_grp: Group | None = None
        self.kee_users_grp: Group | None = None

        self.servers_dict: dict[str, Server] = {}  # authorized servers only
        self.groups: set[str] = set()

        self.get_all_servers()
        self.get_all_groups()

    def open_db(self, reload: bool = False) -> bool:
        self.kee.open_db(reload)
        if self.kee.is_ko:
            return False
        self.kee_grp = self.kee.grp_servers
        self.kee_users_grp = self.kee.grp_users
        return True

    def get_all_servers(self, reload: bool = False, grp_filter: list[str] | None = None) -> dict:
        self.open_db(reload)

        if self.kee_grp is None:
            return {}

        servers_dict: dict[str, Server] = {}
        for entry in self.kee_grp.entries:
            server = Server(entry=entry, servers=self)
            servers_dict[str(entry.title)] = server

        self.servers_dict = filter_servers(servers_dict, grp_filter)

        return self.servers_dict

    def get_all_groups(self, reload: bool = False) -> set:
        self.open_db(reload)

        if self.kee_grp is None or self.kee_users_grp is None:
            return set()

        self.groups = set()
        for entry in self.kee_grp.entries + self.kee_users_grp.entries:
            tags = {val.lower().strip() for val in entry.tags} if entry.tags else []
            self.groups.update(tags) if tags else None

        return self.groups

    def servers_add_groups(self, server_uuids: list[str] | tuple[str, ...], groups: list[str]):
        if self.kee_grp is None:
            raise NoServersGroupError()

        self.open_db()

        save: bool = False

        groups_to_add = [group for group in groups if group != "all"]
        for uuid in server_uuids:
            server = self.find_server_by_uuid(uuid)
            if server is None:
                continue

            new_groups = list(set(server.grp_authorized + groups_to_add))
            if set(new_groups) != set(server.grp_authorized):
                server.grp_authorized = new_groups
                server.save(save_db=False)  # update db without committing changes
                save = True

        if save:
            self.kee.save_db()  # commit db changes to disk

    def servers_remove_groups(self, server_uuids: list[str] | tuple[str, ...], groups: list[str]):
        if self.kee_grp is None:
            raise NoServersGroupError()

        self.open_db()

        save: bool = False

        for uuid in server_uuids:
            server = self.find_server_by_uuid(uuid)
            if server is None:
                continue

            new_groups: list[str] = [g for g in server.grp_authorized if g not in groups]
            if set(new_groups) != set(server.grp_authorized):
                server.grp_authorized = new_groups
                server.save(save_db=False)  # update db without committing changes
                save = True

        if save:
            self.kee.save_db()  # commit db changes to disk

    def csv_import(self, filepath: Path | str, delimiter: str = ";", quotechar: str = '"') -> bool:
        if self.kee_grp is None:
            raise NoServersGroupError()

        if not (delimiter) or len(delimiter) != 1 or delimiter == quotechar:
            raise ValueError(f"Delimiter must be a single character and different from quote character ({quotechar})")
        if not (quotechar) or len(quotechar) != 1:
            raise ValueError("Quote character must be a single character")
        if not Path(filepath).exists():
            raise FileNotFoundError(f"File to import servers does not exist: {filepath}")

        self.open_db(True)
        if self.kee.db is None:
            raise DbNotOpenedError()

        # retrieve existing servers
        entries_dict = {}
        s_entry: Entry
        for s_entry in self.kee_grp.entries:
            entries_dict[(s_entry.title or "").upper()] = s_entry

        # define expected columns
        cols_required = [f.csv_header for f in ServerField if not f.csv_optional]

        # identify file encoding
        encoding = detect_encoding(filepath)
        if not encoding:
            raise translatable_err(ValueError, N_("Unable to detect the encoding of: {file}"), file=filepath)

        # process import file
        with open(filepath, encoding=encoding) as csv_file:
            csv_reader = csv.DictReader(csv_file, delimiter=delimiter, quotechar=quotechar)

            # csv fieldnames standardization
            csv_reader.fieldnames = [header.strip().lower() for header in csv_reader.fieldnames or []]

            # check for missing columns
            missing_cols = [col for col in cols_required if col not in csv_reader.fieldnames]
            if missing_cols:
                msg = N_("Missing columns in the file to import: {columns}")
                raise translatable_err(ValueError, msg, columns=", ".join(missing_cols))

            # read every row first: the import is all or nothing, refused before anything is changed
            rows = list(enumerate(csv_reader, start=2))

            malformed_lines = [str(num) for num, row in rows if None in row or None in row.values()]
            if malformed_lines:
                msg = N_("The number of values doesn't match the header on line(s) {lines}. Nothing was imported.")
                raise translatable_err(ValueError, msg, lines=", ".join(malformed_lines))

            refused_lines = [str(num) for num, row in rows if self._csv_import_row_moves_password(row, entries_dict)]
            if refused_lines:
                msg = N_(
                    "Changing the host, port, instance or type of a server, or whether its certificate is checked,"
                    " requires its password: missing on line(s) {lines}. Nothing was imported."
                )
                raise translatable_err(ValueError, msg, lines=", ".join(refused_lines))

            # process rows
            for row_num, row in rows:
                server_id = row["id"].strip()
                if not server_id:
                    log(f"Row {row_num} ignored: id is missing", logging.WARNING)
                    continue

                # create or retrieve db entry
                if server_id.upper() in entries_dict:
                    s_entry = entries_dict[server_id.upper()]
                else:
                    s_entry = self.kee.db.add_entry(self.kee_grp, "", "", "")

                # update standard and custom properties
                for field in [f for f in ServerField if f.db_kind is _DbKind.NATIVE]:
                    value = row[field.csv_header]
                    if field is ServerField.PWD and not value:
                        continue  # preserve existing password when CSV column is blank
                    setattr(s_entry, field.db_key, value)

                for field in [f for f in ServerField if f.db_kind is _DbKind.CUSTOM]:
                    if field.csv_header not in row:  # optional column missing: no change
                        continue
                    s_entry.set_custom_property(field.db_key, row[field.csv_header])

                # update groups using csv.reader to parse imported string
                groups = row["grp_authorized"].strip()
                if groups:
                    grp_reader = csv.reader([groups], delimiter=delimiter, quotechar=quotechar)
                    s_entry.tags = [grp.strip() for grp in next(grp_reader) if grp.strip()]
                    # replace the characters keepass uses to separate tags (comma and semicolon)
                    s_entry.tags = [grp.replace(",", "_").replace(";", "_") for grp in s_entry.tags]
                else:
                    s_entry.tags = []

            # commit changes
            self.kee.save_db()

            return True

    def _csv_import_row_moves_password(self, row: dict[str, str], entries_dict: dict[str, Entry]) -> bool:
        """True if `row` changes the target of an existing server without giving its password (see ServerTarget)."""
        entry = entries_dict.get(row[ServerField.ID.csv_header].strip().upper())
        if entry is None or row[ServerField.PWD.csv_header].strip():
            return False

        current = Server(self, entry=entry)
        trust_new = row.get(ServerField.TRUST_CERTIFICATE.csv_header)  # optional in csv

        new_target = ServerTarget.of(
            row[ServerField.TYPE.csv_header],
            row[ServerField.HOST.csv_header],
            row[ServerField.PORT.csv_header],
            row[ServerField.SERVER.csv_header],
            current.trust_certificate if trust_new is None else trust_new.strip().lower() == "true",
        )
        return current.target != new_target

    def csv_export(
        self, filepath: Path | str, delimiter: str = ";", overwrite: bool = False, with_passwords: bool = False
    ) -> bool:
        quotechar = '"'

        if self.kee_grp is None:
            raise NoServersGroupError()

        if not delimiter or len(delimiter) != 1 or delimiter == quotechar:
            raise ValueError(f"Delimiter must be a single character and different from quote character ({quotechar})")
        if Path(filepath).exists() and not overwrite:
            raise FileExistsError(f"File to export servers already exists and overwrite is set to False: {filepath}")

        # Create and add header row to rows
        rows = [[f.label for f in ServerField]]

        # Start to construct rows list which will be saved to file
        self.open_db(True)
        for s_entry in self.kee_grp.entries:
            row = []

            # Convert groups list to string using csv.writer (avoid problem for characters similar to delimiter)
            tags = s_entry.tags or []
            if tags:
                output = io.StringIO()
                grp_writer = csv.writer(output, delimiter=delimiter, quotechar=quotechar, quoting=csv.QUOTE_MINIMAL)
                grp_writer.writerow(tags)
                return_size = len(grp_writer.dialect.lineterminator)
                groups = output.getvalue()[:-return_size]  # without the line terminator
            else:
                groups = ""

            # Retrieve attr and append them to current row
            for field in ServerField:
                if field is ServerField.GROUPS:
                    value = groups
                elif field is ServerField.PWD and not with_passwords:
                    value = ""
                elif field.db_kind is _DbKind.NATIVE:
                    value = getattr(s_entry, field.db_key) or ""
                else:  # db_kind == "custom"
                    value = s_entry.get_custom_property(field.db_key)

                row.append(value)

            rows.append(row)

        with open(filepath, mode="w", encoding="utf-8-sig", newline="") as csv_file:
            csv_writer = csv.writer(csv_file, delimiter=delimiter, quotechar=quotechar, quoting=csv.QUOTE_MINIMAL)
            csv_writer.writerows(rows)

        return True

    def find_entry_by_uuid(self, uuid: str) -> Entry | None:
        if self.kee.db is None:
            raise DbNotOpenedError()
        if self.kee_grp is None:
            raise NoServersGroupError()

        entry = self.kee.db.find_entries(uuid=UUID(uuid), first=True)

        return entry if entry and isinstance(entry, Entry) else None

    def find_server_by_uuid(self, uuid: str) -> Server | None:
        entry = self.find_entry_by_uuid(uuid)
        return Server(self, entry=entry) if entry else None

    def audit_snapshot(self) -> dict[str, dict[str, Any]]:
        """uuid -> Server.audit_fields() of every server, to find the ones a bulk action changed"""
        if self.kee_grp is None:
            return {}
        return {str(entry.uuid): Server(self, entry=entry).audit_fields() for entry in self.kee_grp.entries}


class ServerType(Enum):
    mssql = "SQL Server"
    postgre = "PostgreSQL"

    @property
    def server_only(self) -> bool:
        """Whether only the server can query this type, the client then never offering it. None today: kept for a
        type whose driver would only run on the server."""
        return False

    @property
    def verifies_certificate(self) -> bool:
        return self is not ServerType.mssql


class Server:
    AUDIT_SECRETS: ClassVar[tuple[str, ...]] = ("password",)  # audit fields only telling if a secret changed

    def __init__(self, servers: Servers, entry: Entry | None = None):
        self.servers: Servers = servers

        self.uuid: str = ""
        self.id: str = ""
        self.description: str = ""
        self.user: str = ""
        self.password: str = ""
        self.type: str = ServerType.mssql.name
        self.charset: str = ""
        self.database: str = ""
        self.host: str = ""
        self.port: str = DEFAULT_PORT  # a string, not an int
        self.server: str = ""
        self.login_timeout: int = 60
        self.timeout: int = 300
        self.max_concurrency: int = DEFAULT_MAX_CONCURRENCY  # for Pytre_Server, all users together
        self.trust_certificate: bool = False
        self.grp_authorized: list[str] = []

        if entry:
            self._load_from_entry(entry)

    @property
    def target(self) -> ServerTarget:
        return ServerTarget.of(self.type, self.host, self.port, self.server, self.trust_certificate)

    def audit_fields(self) -> dict[str, Any]:
        """The fields of the server the audit log follows. Those in AUDIT_SECRETS hold a fingerprint of a secret,
        never the secret itself (see secret_fingerprint): only their change is logged."""
        return {
            "id": self.id,
            "description": self.description,
            "type": self.type,
            "host": self.host,
            "port": self.port,
            "server": self.server,
            "trust_certificate": self.trust_certificate,
            "database": self.database,
            "user": self.user,
            "password": secret_fingerprint(self.password),
            "charset": self.charset,
            "login_timeout": self.login_timeout,
            "timeout": self.timeout,
            "max_concurrency": self.max_concurrency,
            "grp_authorized": set(self.grp_authorized),
        }

    def to_dict(self) -> dict:
        return {
            "uuid": self.uuid,
            "id": self.id,
            "description": self.description,
            "user": self.user,
            "password": self.password,
            "type": self.type,
            "charset": self.charset,
            "database": self.database,
            "host": self.host,
            "port": self.port,
            "server": self.server,
            "login_timeout": self.login_timeout,
            "timeout": self.timeout,
            "max_concurrency": self.max_concurrency,
            "trust_certificate": self.trust_certificate,
            "grp_authorized": self.grp_authorized,
        }

    def __repr__(self) -> str:
        return str(self.to_dict())

    def __str__(self) -> str:
        return str(self.to_dict())

    def _load_from_entry(self, s_entry: Entry):
        # set attributes from keepass standard and custom properties
        self.uuid = str(s_entry.uuid)
        self.id = str(s_entry.title)
        self.description = str(s_entry.notes or "")
        self.user = str(s_entry.username or "")
        self.password = str(s_entry.password or "")

        self.type = s_entry.get_custom_property(ServerField.TYPE.db_key) or self.type
        self.database = s_entry.get_custom_property(ServerField.DATABASE.db_key) or self.database
        self.host = s_entry.get_custom_property(ServerField.HOST.db_key) or self.host
        self.port = s_entry.get_custom_property(ServerField.PORT.db_key) or self.port
        self.server = s_entry.get_custom_property(ServerField.SERVER.db_key) or self.server
        self.charset = (s_entry.get_custom_property(ServerField.CHARSET.db_key) or "").upper()  # force upper

        login_timeout = s_entry.get_custom_property(ServerField.LOGIN_TIMEOUT.db_key) or ""
        if login_timeout.isdigit():
            self.login_timeout = int(login_timeout)

        timeout = s_entry.get_custom_property(ServerField.TIMEOUT.db_key) or ""
        if timeout.isdigit():
            self.timeout = int(timeout)

        max_concurrency = s_entry.get_custom_property(ServerField.MAX_CONCURRENCY.db_key) or ""
        if max_concurrency.isdigit() and int(max_concurrency) >= 1:
            self.max_concurrency = int(max_concurrency)

        trust_cert = s_entry.get_custom_property(ServerField.TRUST_CERTIFICATE.db_key) or ""
        self.trust_certificate = trust_cert.lower() == "true"

        # Retrieve groups from keepass entry tags
        tags = s_entry.tags or []
        for tag in tags:
            group = tag.lower().strip()
            self.grp_authorized.append(group)

        # modify charset if not set, depending on server type
        if self.charset:
            pass
        elif self.type == ServerType.mssql.name:
            self.charset: str = "UTF-8"
        elif self.type == ServerType.postgre.name:
            self.charset: str = "UTF8"

    def reload(self) -> None:
        self.servers.open_db(True)
        entry = self.servers.find_entry_by_uuid(self.uuid)
        if entry is not None:
            self._load_from_entry(entry)

    def save(self, save_db: bool = True) -> None:
        """Updates the server's entry in memory. If `save_db` is False then save_db() is not called -
        the caller is responsible for persisting the change."""

        if self.servers.kee_grp is None:
            raise NoServersGroupError()

        if not self.id or self.id == "":
            raise ValueError("Server must have an id")

        self.servers.open_db(save_db)  # batching (save_db=False) shouldn't reload to avoid discarding earlier changes
        if self.servers.kee.db is None:
            raise DbNotOpenedError()

        # control
        if [s for s in self.servers.get_all_servers().values() if s.id == self.id and not s.uuid == self.uuid]:
            raise translatable_err(ValueError, N_("The id '{id}' is already used"), id=self.id)
        if not str(self.timeout).isdigit():
            msg = N_("The value of timeout must be a number: {value}")
            raise translatable_err(ValueError, msg, value=self.timeout)
        if not str(self.login_timeout).isdigit():
            msg = N_("The value of login_timeout must be a number: {value}")
            raise translatable_err(ValueError, msg, value=self.login_timeout)
        if not str(self.max_concurrency).isdigit() or int(self.max_concurrency) < 1:
            msg = N_("The value of max_concurrency must be at least 1: {value}")
            raise translatable_err(ValueError, msg, value=self.max_concurrency)

        # Get existing entry or create a new one
        entry = self.servers.kee.db.find_entries(uuid=UUID(self.uuid), first=True) if self.uuid else None
        if not entry:
            entry = self.servers.kee.db.add_entry(self.servers.kee_grp, "", "", "")
            self.uuid = str(entry.uuid)
        elif not isinstance(entry, Entry):
            raise TypeError("Unexpected type from find_entries() with first=True")

        # Update entry
        entry.title = self.id
        entry.notes = self.description
        entry.username = self.user
        entry.password = self.password
        entry.set_custom_property(ServerField.TYPE.db_key, self.type)
        entry.set_custom_property(ServerField.CHARSET.db_key, self.charset)
        entry.set_custom_property(ServerField.DATABASE.db_key, self.database)
        entry.set_custom_property(ServerField.HOST.db_key, self.host)
        entry.set_custom_property(ServerField.PORT.db_key, self.port)
        entry.set_custom_property(ServerField.SERVER.db_key, self.server)
        entry.set_custom_property(ServerField.LOGIN_TIMEOUT.db_key, str(self.login_timeout))
        entry.set_custom_property(ServerField.TIMEOUT.db_key, str(self.timeout))
        entry.set_custom_property(ServerField.MAX_CONCURRENCY.db_key, str(self.max_concurrency))
        entry.set_custom_property(ServerField.TRUST_CERTIFICATE.db_key, "true" if self.trust_certificate else "false")

        # Sanitize grp: keepass uses comma and semicolon to separate tags
        entry.tags = [grp.replace(",", "_").replace(";", "_") for grp in self.grp_authorized]

        if save_db:
            self.servers.kee.save_db()
        self.servers.get_all_groups(reload=False)

    def delete(self) -> None:
        self.servers.open_db()
        if self.servers.kee.db is None:
            raise DbNotOpenedError()

        s_entry = self.servers.kee.db.find_entries(uuid=UUID(self.uuid), first=True)
        if s_entry is None:
            raise LookupError("Server not found")
        elif not isinstance(s_entry, Entry):
            raise TypeError("Unexpected type from find_entries() with first=True")

        s_entry.delete()
        self.servers.kee.save_db()


def filter_servers(servers: dict[str, Server], grp_filter: list[str] | None) -> dict[str, Server]:
    if grp_filter is None:
        return servers

    filtered_servers: dict[str, Server] = {}
    grp_filter_set = set(grp_filter)

    for server in servers.values():
        if not server.grp_authorized or set(server.grp_authorized) & grp_filter_set:
            filtered_servers[str(server.id)] = server

    return filtered_servers


if __name__ == "__main__":
    kee = Kee()
    servers = Servers(kee)

    print("--------------")
    print("Servers list :")
    for self in servers.get_all_servers().values():
        print(self)
    print("--------------")

    print(f"Groups list: {servers.groups}")
