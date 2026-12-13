import logging
from pathlib import Path

from Pytre_Core import utils
from Pytre_Core.context import AppContext, UserContext
from Pytre_Core.sql_query.loader import orphan_queries
from Pytre_Core.sql_query.log_utils import log as _log
from Pytre_Core.sql_query.query import Query
from Pytre_Core.sql_query.query_execute import QueryExecute


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


if __name__ == "__main__":
    utils.setup_standalone_logging()

    app_ctx = AppContext()
    user_ctx = UserContext(app_ctx.users)

    sql_script = next(iter(Path(app_ctx.settings.queries_folder).glob("*.sql")))
    sql_script = Path(app_ctx.settings.queries_folder) / "ZCOMP.sql"

    my_query = Query(app_ctx, user_ctx, sql_script)
    my_query.update_values()
    log(my_query.get_exec_config())
    log(my_query.get_cmd_for_debug())

    query_execute = QueryExecute(app_ctx, user_ctx, query=my_query)
    query_execute.execute(file_output=True)

    orphan_queries(app_ctx, user_ctx, app_ctx.settings.queries_folder)
