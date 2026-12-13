import asyncio
import logging
import traceback
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote_plus

from fastapi import FastAPI, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware

from Pytre_Core.context import AppContext, AppMode
from Pytre_Core.local_channel_protocol import LocalChannelError
from Pytre_Core.logs_central import ServerDriven
from Pytre_Core.utils import log as _log
from Pytre_Server.https_required import https_required_middleware
from Pytre_Server.jobs import ZSTD_AVAILABLE
from Pytre_Server.local_sign_in import LocalSignIn
from Pytre_Server.log_buffer import BUFFER_MAX_SIZE_MB, setup_log_buffer
from Pytre_Server.logs import LOG_BACKUP_COUNT
from Pytre_Server.query_catalog import QueryCatalog
from Pytre_Server.routes.admin_auth import AdminAuthRequired, admin_auth_required_handler, admin_session_middleware
from Pytre_Server.routes.admin_router import router as admin_router
from Pytre_Server.routes.client_router import router as client_router
from Pytre_Server.routes.sso_callback import router as sso_callback_router
from Pytre_Server.server_state import ServerResources, ServerState


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


def os_error_handler(request: Request, exc: Exception) -> Response:
    """Catch all OSError no route handled. For instance failing to save the settings database."""
    details = "".join(traceback.format_exception(exc))
    log(f"Unhandled OSError on {request.method} {request.url.path}:\n{details}", logging.ERROR)

    # Only an authenticated admin may see file paths, and redirecting a GET could loop on itself
    if getattr(request.state, "admin_username", None) is not None and request.method != "GET":
        section = "/".join(request.url.path.split("/")[:3])  # /admin/users/x/delete -> /admin/users
        url = f"{section}?error={quote_plus(str(exc))}"
        return RedirectResponse(url, status_code=status.HTTP_303_SEE_OTHER)

    return JSONResponse(
        {"detail": "Server storage error, see server logs"}, status_code=status.HTTP_503_SERVICE_UNAVAILABLE
    )


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Context function to manage server startup and shutdown tasks. The server doesn't start if the registry of the
    client sessions can't be opened: no client could sign in. Nor if the local sign-in is asked for and its channel
    can't be opened, e.g. already taken by another process."""
    state: ServerState = app.state.server
    resources = state.resources

    # startup: the sessions before any request or local sign-in, then the background cleanups
    await resources.sessions.open()

    local_sign_in: LocalSignIn | None = None
    if app.state.local_sign_in_port is not None:
        try:
            local_sign_in = LocalSignIn(app, app.state.local_sign_in_port)
            local_sign_in.start()
        except LocalChannelError as e:
            log(f"Local sign-in can't start, stopping the server: {e}", logging.CRITICAL)
            await resources.sessions.close()
            raise

    cleanup_tasks = [
        asyncio.create_task(resources.jobs.periodic_cleanup()),
        asyncio.create_task(resources.sessions.periodic_cleanup()),
    ]

    log("Server started", logging.INFO)

    yield

    # shutdown: the local sign-in first, then the cleanups, then the jobs, which give their SQL connections back
    if local_sign_in is not None:
        await local_sign_in.stop()

    for task in cleanup_tasks:
        task.cancel()
    await asyncio.gather(*cleanup_tasks, return_exceptions=True)
    await resources.jobs.close_all()

    # once no job uses them: the SQL drivers, then the execution logs
    await resources.shutdown_drivers()

    if resources.execution_logs is not None:
        resources.execution_logs.stop()

    # last, close sessions as nothing can create or rotate one anymore
    await resources.sessions.close()


def create_app(
    master_key: str,
    batch_size: int = 5000,
    max_concurrency_per_user: int = 4,
    local_sign_in_port: int | None = None,
    log_buffer_mb: int = BUFFER_MAX_SIZE_MB,
    log_backups: int = LOG_BACKUP_COUNT,
    log_file: Path | str | None = None,
) -> FastAPI:
    """Build and configure the FastAPI app. With `local_sign_in_port`, the port the server listens on, the clients
    of this machine can sign in to the accounts of type Local through the channel of that port, see LocalSignIn."""

    # setup log_buffer
    log_buffer = setup_log_buffer(max_mb=log_buffer_mb, backup_count=log_backups, log_file=log_file)

    # create app
    app = FastAPI(title="Pytre Server", lifespan=_lifespan)
    _app_ctx = AppContext(master_key=master_key, mode=AppMode.SERVER)

    execution_logs: ServerDriven | None = None
    if _app_ctx.settings.logs_are_on:
        execution_logs = ServerDriven(logs_folder=_app_ctx.settings.logs_folder)
        execution_logs.check_db()  # create or update (if needed) now and not on the first logged execution

    try:
        query_catalog = QueryCatalog.load(_app_ctx.settings.queries_folder)
    except (ValueError, OSError) as e:
        log(f"No query loaded: {e}", logging.WARNING)
        query_catalog = QueryCatalog.create_empty(str(e))

    app.state.server = ServerState(
        app_ctx=_app_ctx,
        query_catalog=query_catalog,
        batch_size=batch_size,
        max_concurrency_per_user=max_concurrency_per_user,
        resources=ServerResources(execution_logs=execution_logs, log_buffer=log_buffer),
    )

    app.state.local_sign_in_port = local_sign_in_port  # channel opened by _lifespan()

    # add middlewares
    app.add_middleware(BaseHTTPMiddleware, dispatch=admin_session_middleware)  # admin webui timeout on inactivity
    app.add_middleware(BaseHTTPMiddleware, dispatch=https_required_middleware)  # last, runs first: refuses before all

    # declare routes
    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse(url="/admin")

    app.include_router(client_router)
    app.include_router(admin_router)
    app.include_router(sso_callback_router)  # shared by the web administration and the client

    # add exception handlers
    app.add_exception_handler(AdminAuthRequired, admin_auth_required_handler)  # redirect when no valid admin session
    app.add_exception_handler(OSError, os_error_handler)  # storage errors not handled by the routes

    # startup logs
    log(f"Settings database used: {_app_ctx.kee.file}", logging.INFO)

    if not ZSTD_AVAILABLE:
        log("No zstd module: the batches of the jobs will be sent uncompressed", logging.WARNING)

    if _app_ctx.settings.plain_http_allowed:
        log("Plain HTTP is allowed, see the settings", logging.INFO)

    return app


if __name__ == "__main__":
    import uvicorn

    from Pytre_Server.logs import setup_file_logging, setup_terminal_logging
    from Pytre_Server.master_key import get_master_key_interactive

    setup_terminal_logging(logging.DEBUG)

    log_file = "./Pytre_Server.log"  # specify a file to allow file logging
    setup_file_logging(log_file)

    master_key = get_master_key_interactive()
    if master_key is None:
        print("Startup cancelled: no master password configured.")
    else:
        uvicorn.run(create_app(master_key=master_key, log_file=log_file), host="0.0.0.0", port=8000)
