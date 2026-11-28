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
from Pytre_Core.logs_central import ServerDriven
from Pytre_Core.utils import log as _log

from Pytre_Server.jobs import ZSTD_AVAILABLE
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
    """Context function to manage server startup and shutdown tasks"""
    state: ServerState = app.state.server

    cleanup_task = asyncio.create_task(state.resources.jobs.periodic_cleanup())

    yield

    cleanup_task.cancel()
    await asyncio.gather(cleanup_task, return_exceptions=True)
    await state.resources.jobs.close_all()

    await state.resources.shutdown_drivers()

    if state.resources.execution_logs is not None:
        state.resources.execution_logs.stop()


def create_app(
    master_key: str,
    batch_size: int = 5000,
    max_concurrency_per_user: int = 4,
    log_buffer_mb: int = BUFFER_MAX_SIZE_MB,
    log_backups: int = LOG_BACKUP_COUNT,
    log_file: Path | str | None = None,
) -> FastAPI:
    """Build and configure the FastAPI app"""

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

    # add middleware (to allow for admin webui timeout on inactivity)
    app.add_middleware(BaseHTTPMiddleware, dispatch=admin_session_middleware)

    # declare routes
    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse(url="/admin")

    app.include_router(client_router)
    app.include_router(admin_router)
    app.include_router(sso_callback_router)  # shared by the web administration and the client

    # exception handler to redirect to /admin/login when no valid admin session
    app.add_exception_handler(AdminAuthRequired, admin_auth_required_handler)

    # exception handler for storage errors not handled by the routes
    app.add_exception_handler(OSError, os_error_handler)

    if not ZSTD_AVAILABLE:
        log("No zstd module: the batches of the jobs will be sent uncompressed", logging.WARNING)

    log("Server started", logging.INFO)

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
        uvicorn.run(create_app(master_key=master_key, log_file=log_file), host="127.0.0.1", port=8000)
