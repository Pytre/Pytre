import logging
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from Pytre_Core.context import AppContext, UserContext
from Pytre_Core.i18n import N_, _, make_translatable, translatable_err, translated_msg
from Pytre_Core.remote_http import RemoteError
from Pytre_Core.remotes import RemoteServer
from Pytre_Core.servers import Server, Servers
from Pytre_Core.sql_query.file_parser import FileParser
from Pytre_Core.sql_query.log_utils import log as _log
from Pytre_Core.sql_query.query import Query
from Pytre_Core.users import User


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


# ------------------------------------------------------------------------------------------
# Results of a loading
# ------------------------------------------------------------------------------------------
class QuerySource(StrEnum):
    """Where a query comes from"""

    FILE = "file"  # a .sql file of a local folder
    REMOTE = "remote"  # the catalog of a remote server


class QueryBuildError(Exception):
    """A query that couldn't be built: where it comes from, and why. Collected rather than raised, so that the
    other queries are still built"""

    def __init__(self, src_type: QuerySource, src_id: str, error: Exception) -> None:
        if src_type is QuerySource.REMOTE:
            msgid = N_("Error creating the remote query of '{source}': {type}, {error}")
        else:
            msgid = N_("Error creating the query of '{source}': {type}, {error}")

        values = {"source": src_id, "type": type(error).__name__, "error": error}

        super().__init__(msgid.format(**values))
        make_translatable(self, msgid, **values)

        self.src_type = src_type
        self.src_id = src_id  # its file name, or the id of its remote
        self.error = error

    @property
    def cause(self) -> str:
        """Why it failed, in English: the same for the queries failing for the same reason"""
        return f"{type(self.error).__name__}, {self.error}"


@dataclass(frozen=True)
class QueriesLoad:
    """Queries loaded from a source and the errors of the loading: the queries that couldn't be built, or the
    loading itself failing. Their text is in English, translated_msg() gives the one to show"""

    queries: list[Query]
    errors: list[Exception]


@dataclass(frozen=True)
class RemoteQueriesLoad(QueriesLoad):
    """Queries loaded from a remote server, and its error when it couldn't answer: its previous list is kept"""

    remote_server: RemoteServer
    remote_error: RemoteError | None

    @property
    def remote_error_msg(self) -> str:
        """The error of the remote server worded for the user, empty when it answered"""
        if self.remote_error is None:
            return ""

        remote_id = self.remote_server.description or self.remote_server.id_on_remote
        error = translated_msg(self.remote_error)
        return _("The remote couldn't connect to {remote}:\n{error}").format(remote=remote_id, error=error)


# ------------------------------------------------------------------------------------------
# Loading and building of the queries
# ------------------------------------------------------------------------------------------
def load_files(folder: Path) -> tuple[list[FileParser], list[Exception]]:
    """Parses every .sql file in `folder` into a FileParser.
    Files failing to parse are ignored and their errors are collected instead."""

    if not Path(folder).is_dir():
        msg = N_("Error: the folder {folder} wasn't found or isn't accessible!")
        raise translatable_err(ValueError, msg, folder=Path(folder))

    parsers: list[FileParser] = []
    errors: list[Exception] = []

    files = list(Path(folder).glob("*.sql"))
    for file in files:
        try:
            parser = FileParser(Path(file))
        except Exception as e:
            msg = N_("Error loading '{file}': {type}, {error}")
            error = translatable_err(Exception, msg, file=Path(file).name, type=e.__class__.__name__, error=e)
            errors.append(error)
            log(error, level=logging.WARNING)
            continue  # skipped, others are still loaded

        parsers.append(parser)

    return parsers, errors


def build_queries_from_parsers(
    app_ctx: AppContext, user_ctx: UserContext, parsers: list[FileParser]
) -> tuple[list[Query], list[QueryBuildError]]:
    """Builds a Query per parser, for user.
    Parsers that fail to build are skipped and their errors are collected instead, for the caller to log."""

    queries: list[Query] = []
    errors: list[QueryBuildError] = []

    for parser in parsers:
        try:
            my_query = Query(app_ctx, user_ctx, parser)
        except Exception as e:
            errors.append(QueryBuildError(src_type=QuerySource.FILE, src_id=parser.filename.name, error=e))
            continue  # skipped, others are still built

        queries.append(my_query)

    queries.sort(key=lambda k: k.name)

    return queries, errors


def build_queries_from_remote(
    app_ctx: AppContext, user_ctx: UserContext, remote_server: RemoteServer
) -> tuple[list[Query], list[QueryBuildError]]:
    """Builds a Query per entry in remote_server.serialized_queries.
    Entries that fail to deserialize are skipped and their errors are collected instead, for the caller to log."""

    queries: list[Query] = []
    errors: list[QueryBuildError] = []

    for data in remote_server.serialized_queries:
        try:
            my_query = Query.deserialize(app_ctx, user_ctx, data, remote_server=remote_server)
        except (KeyError, ValueError) as e:
            errors.append(QueryBuildError(src_type=QuerySource.REMOTE, src_id=remote_server.id_on_remote, error=e))
            continue  # skipped, others are still built

        queries.append(my_query)

    queries.sort(key=lambda k: k.name)

    return queries, errors


def load_local_queries(app_ctx: AppContext, user_ctx: UserContext, folder: Path) -> QueriesLoad:
    """Loads and builds every query of `folder`. Never raises: a load failing gives no query and its error, so that a
    caller waiting for it in another thread always gets an answer. The queries failing to build are logged."""
    try:
        parsers, load_errors = load_files(folder)
        queries, build_errors = build_queries_from_parsers(app_ctx, user_ctx, parsers)
    except Exception as e:
        return QueriesLoad(queries=[], errors=[e])

    for error in build_errors:
        log(error, level=logging.WARNING)

    return QueriesLoad(queries=queries, errors=load_errors + build_errors)


def load_remote_queries(app_ctx: AppContext, user_ctx: UserContext, remote_server: RemoteServer) -> RemoteQueriesLoad:
    """Fetches the queries of `remote_server` then builds them. Never raises, as load_local_queries(). When the
    remote couldn't answer, its error is given with the queries it answered last. The queries failing to build are
    logged."""
    try:
        remote_server.get_serialized_queries(user_ctx.display_format)
        queries, build_errors = build_queries_from_remote(app_ctx, user_ctx, remote_server)
    except Exception as e:
        return RemoteQueriesLoad(queries=[], errors=[e], remote_server=remote_server, remote_error=None)

    for error in build_errors:
        log(error, level=logging.WARNING)

    return RemoteQueriesLoad(
        queries=queries, errors=list(build_errors), remote_server=remote_server, remote_error=remote_server.last_error
    )


# ------------------------------------------------------------------------------------------
# Queries a user may see
# ------------------------------------------------------------------------------------------
def filter_queries(servers: Servers, queries: list[Query], server_id: str, user: User) -> list[Query]:
    """Returns the queries from `queries` that user may run on server_id:
    authorized for the server, authorized for the query, and query not hidden from them."""

    filtered: list[Query] = []

    # check if user is authorized for server
    all_servers: Servers = servers
    server: Server | None = all_servers.servers_dict.get(server_id, None)
    if server is None:
        return []
    if not user.admin and server.grp_authorized != [] and not set(user.groups) & set(server.grp_authorized):
        return []

    # check which query user can see
    for query in queries:
        # ignore query if it's not for server_id
        if server_id not in query.servers_id:
            continue

        # ignore query if user not allowed to access it
        if not _is_query_authorized(query, user):
            continue

        # finally check hidden property to determine if query must be listed
        if query.hide == 0 or (user.admin and query.hide != 2):
            filtered.append(query)

    return filtered


def _is_query_authorized(query: Query, user: User) -> bool:
    """Admins access every query. A query without groups is open to everyone, except users excluded
    from the "all" group: they only access queries shared with one of their own groups."""
    if user.admin:
        return True
    if not query.grp_authorized:
        return not user.no_all_group
    return bool(set(user.groups) & set(query.grp_authorized))


# ------------------------------------------------------------------------------------------
# Queries without an existing server
# ------------------------------------------------------------------------------------------
def orphan_queries(app_ctx: AppContext, user_ctx: UserContext, folder: Path) -> list[Path]:
    """Returns .sql files in `folder` with declared servers no longer existing in app_ctx"""

    if not Path(folder).is_dir():
        msg = N_("Error: the folder {folder} wasn't found or isn't accessible!")
        raise translatable_err(ValueError, msg, folder=folder)

    orphan_files: list[Path] = []

    all_ids = app_ctx.servers.servers_dict.keys()

    files = list(Path(folder).glob("*.sql"))
    for file in files:
        try:
            query = Query(app_ctx, user_ctx, Path(file))
            if not set(query.servers_id) & set(all_ids):
                orphan_files.append(Path(file))
                log(f"No existing server for '{Path(file).name}'", logging.WARNING)
        except Exception as e:
            error = f"Error loading '{Path(file).name}': {e.__class__.__name__}, {e}"
            log(error, logging.WARNING)
            continue  # skipped, others are still checked

    return orphan_files
