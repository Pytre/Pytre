from pathlib import Path
from typing import Self

from Pytre_Core.context import AppContext, UserContext
from Pytre_Core.formats import CsvFormat, DisplayFormat
from Pytre_Core.remotes import RemoteServer
from Pytre_Core.sql_query.cmd_builder import CmdBuilder
from Pytre_Core.sql_query.execute_config import LocalExecuteCfg, RemoteExecuteCfg
from Pytre_Core.sql_query.file_parser import FileParser
from Pytre_Core.sql_query.parameters import SqlParam, SqlParameters


class Query:
    def __init__(self, app_ctx: AppContext, user_ctx: UserContext, source: Path | FileParser = Path()):
        """source can be a Path (it will be read and parsed)
        or an already-built FileParser (reused as-is without disk read)"""
        parser = source if isinstance(source, FileParser) else FileParser(source)
        self.remote_server: RemoteServer | None = None  # set afterwards by the caller, or by deserialize()

        self.app_ctx: AppContext = app_ctx
        self.user_ctx: UserContext = user_ctx
        self.filename: Path = parser.filename
        self.file_content: str = parser.content
        self.infos: dict = parser.extract_header_infos()
        self.raw_cmd: str = parser.extract_raw_command()

        self.name: str = self.infos.get("code", self.filename.stem)
        self.hide: int = self._set_hide_level()
        self.description: str = self._set_description()
        self.grp_authorized: list[str] = self.infos.get("grp_authorized", [])

        all_servers_id = list(app_ctx.servers.servers_dict.keys()) if app_ctx.acts_as_server else []
        self.servers_id: list[str] = self.infos.get("servers", all_servers_id)

        self.parameters = SqlParameters(self.user_ctx.display_format, self.user_ctx.user, self.file_content)
        self.cmd_builder = CmdBuilder(self.raw_cmd, self.parameters)

    @property
    def file_id(self):
        """Filesystem-guaranteed unique identifier for this query. Used for server-side wire identity."""
        return self.filename.stem

    @property
    def display_format(self) -> DisplayFormat:
        """Format the parameters' display values are written in"""
        return self.parameters.display_format

    def _set_hide_level(self) -> int:
        hide: str = self.infos.get("hide", "0")
        return int(hide) if hide.isdigit() else 0

    def _set_description(self) -> str:
        description: str = self.infos.get("description", "")
        if self.hide:
            description = f"({'*' * self.hide}) {description}"

        return description

    # ------------------------------------------------------------------------------------------
    # Parameters, handled by SqlParameters
    # ------------------------------------------------------------------------------------------
    def reset_values(self):
        self.parameters.reset_values()

    def set_display_values(self, values: dict[str, str]) -> None:
        """Set display values from a dict with param_id as key and validate them.
        Raise KeyError if key doesn't exist and ValueError if value is not valid."""
        self.parameters.set_display_values(values)

    def update_values(self, key: str | None = None) -> bool:
        """Update the SQL value of the `key` parameter, of every parameter when `key` is None. False if `key` is
        unknown"""
        return self.parameters.update_values(key)

    def values_ok(self, key: str | None = None) -> bool:
        """Whether the value of the `key` parameter is valid, of every parameter when `key` is None. False if `key`
        is unknown"""
        return self.parameters.validate(key)

    # ------------------------------------------------------------------------------------------
    # Command to execute, built by CmdBuilder
    # ------------------------------------------------------------------------------------------
    def get_cmd_for_debug(self) -> str:
        return self.cmd_builder.build_debug_command()

    def get_params_for_debug(self, only_inlined: bool = False) -> dict[int, int]:
        """Position and length of the parameters once replaced by their values"""
        return self.cmd_builder.params_pos_for_debug(only_inlined)

    def get_exec_config(
        self, server_id: str = "", file_output: bool = True, csv_format: CsvFormat | None = None
    ) -> LocalExecuteCfg | RemoteExecuteCfg:
        """Configuration to execute the query on `server_id`, from the remote server's when set.
        `csv_format` is the one the result is written in, the standard one if None."""
        if self.remote_server:
            return self.cmd_builder.build_exec_remote_cfg(
                self.remote_server, self.name, self.file_id, file_output=file_output, csv_format=csv_format
            )
        else:
            select_server_id: str = server_id or (self.servers_id[0] if self.servers_id else "")
            return self.cmd_builder.build_exec_local_cfg(
                select_server_id, self.name, file_output=file_output, csv_format=csv_format
            )

    def get_template_hash(self) -> str:
        return self.cmd_builder.get_template_hash()

    # ------------------------------------------------------------------------------------------
    # Serialization / Deserialization
    # ------------------------------------------------------------------------------------------
    def serialize(self) -> dict:
        display_params: dict[str, str] = {}
        param: SqlParam
        for key, param in self.parameters.params.items():
            display_params[key] = param.display_value

        return {
            "remote_server": self.remote_server.serialize() if self.remote_server else None,
            "filename": str(self.filename),
            "file_content": self.file_content,
            "infos": self.infos,
            "raw_cmd": self.raw_cmd,
            "name": self.name,
            "hide": self.hide,
            "description": self.description,
            "grp_authorized": self.grp_authorized,
            "servers_id": self.servers_id,
            "display_params": display_params,
            "display_format": self.display_format.to_dict(),
            "cmd_template": self.cmd_builder.template,
        }

    @classmethod
    def deserialize(
        cls, app_ctx: AppContext, user_ctx: UserContext, data: dict, remote_server: RemoteServer | None = None
    ) -> Self:
        """Rebuilds a Query from serialize(). `remote_server` overrides data["remote_server"] when given."""

        if not remote_server and data["remote_server"]:
            remote_server = RemoteServer.deserialize(data["remote_server"])

        user_infos = remote_server.remote.user_infos if remote_server else None
        query_user_ctx = user_ctx.with_remote_user_infos(user_infos)  # return as is if no user_infos
        query: Self = cls(app_ctx, query_user_ctx)

        query.remote_server = remote_server
        query.filename = Path(data["filename"])
        query.file_content = data["file_content"]
        query.infos = data["infos"]
        query.raw_cmd = data["raw_cmd"]
        query.name = data["name"]
        query.hide = data["hide"]
        query.description = data["description"]
        query.grp_authorized = data["grp_authorized"]
        query.servers_id = data["servers_id"]

        display_format = DisplayFormat.from_dict(data["display_format"])  # format display_params were rendered with
        query.parameters = SqlParameters(display_format, query_user_ctx.user, query.file_content)
        query.cmd_builder = CmdBuilder(query.raw_cmd, query.parameters)

        display_params: dict[str, str] = data["display_params"]
        query.set_display_values(display_params)

        return query
