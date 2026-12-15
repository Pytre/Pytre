"""
uvicorn as the server runs it, in a terminal or as a Windows service: its server, which tells when it serves and when
it stops, and its messages, sent to the server's logs.
"""

import copy
import logging
import threading
from collections.abc import Callable
from typing import Any

import uvicorn
from uvicorn.config import LOGGING_CONFIG as UVICORN_LOGGING_CFG

from Pytre_Core.utils import LOGGER_ROOT_NAME

UVICORN_LOGGER_NAME: str = "uvicorn"  # name of uvicorn's messages in the server's logs


# ------------------------------------------------------------------------------------------
# Server
# ------------------------------------------------------------------------------------------
class UvicornServer(uvicorn.Server):
    """uvicorn's server, telling `on_started` once it serves: its port is taken by then, unlike when the
    application's lifespan starts. Sets `stopping` as soon as it stops, before waiting for the requests in progress:
    the responses without end (the live logs of the web admin) end then, instead of holding up the stop."""

    def __init__(self, config: uvicorn.Config, stopping: threading.Event):
        super().__init__(config)
        self.stopping: threading.Event = stopping
        self.on_started: Callable[[], None] | None = None

    async def startup(self, sockets=None) -> None:
        await super().startup(sockets)  # sys.exit() if it can't start
        if self.started and self.on_started is not None:
            self.on_started()

    async def shutdown(self, sockets=None) -> None:
        self.stopping.set()
        await super().shutdown(sockets)


# ------------------------------------------------------------------------------------------
# Logs of uvicorn
# ------------------------------------------------------------------------------------------
class _ToOurLogs(logging.Handler):
    """Passes each message to the handlers of the server's logs as they are when it's written, those added after
    included, named UVICORN_LOGGER_NAME: uvicorn writes all of them as "uvicorn.error", whatever their level"""

    def emit(self, record: logging.LogRecord) -> None:
        ours = logging.getLogger(LOGGER_ROOT_NAME)
        if ours.isEnabledFor(record.levelno):
            renamed = copy.copy(record)  # the record itself stays uvicorn's
            renamed.name = UVICORN_LOGGER_NAME
            ours.handle(renamed)


def send_uvicorn_logs_to_ours() -> None:
    """Sends the messages of uvicorn (startup, port already taken, error not caught in a request...) to the server's
    logs: terminal, log file, web admin and Event Log, instead of only to its own terminal handler"""
    uvicorn_logger = logging.getLogger("uvicorn.error")

    if not any(isinstance(handler, _ToOurLogs) for handler in uvicorn_logger.handlers):  # once, even if called again
        uvicorn_logger.addHandler(_ToOurLogs())

    uvicorn_logger.setLevel(logging.INFO)
    uvicorn_logger.propagate = False  # not straight to the root logger too: it gets them through ours, once


def uvicorn_access_log_config() -> dict[str, Any]:
    """Logging configuration given to uvicorn in the terminal: its access log only, one line per request,
    kept out of the server's logs. Without one, uvicorn's default configuration would remove the handler of
    send_uvicorn_logs_to_ours()."""
    default = copy.deepcopy(UVICORN_LOGGING_CFG)
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"access": default["formatters"]["access"]},
        "handlers": {"access": default["handlers"]["access"]},
        "loggers": {"uvicorn.access": default["loggers"]["uvicorn.access"]},
    }
