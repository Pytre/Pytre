"""
Tests for Pytre_Server/uvicorn_server.py: the server, with uvicorn serving for real on a free port, and its messages
sent to the server's logs
"""

import asyncio
import logging
import logging.config
import socket
import threading
import time

import pytest
import uvicorn

from Pytre_Core.utils import LOGGER_ROOT_NAME
from Pytre_Server.uvicorn_server import (
    UVICORN_LOGGER_NAME,
    UvicornServer,
    _ToOurLogs,
    send_uvicorn_logs_to_ours,
    uvicorn_access_log_config,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def restored_loggers():
    """Puts the handlers, level and propagation of the loggers the tests change back as they were"""
    loggers = [logging.getLogger(name) for name in (LOGGER_ROOT_NAME, "uvicorn.error", "uvicorn.access")]
    saved = [(logger, list(logger.handlers), logger.level, logger.propagate) for logger in loggers]
    yield
    for logger, handlers, level, propagate in saved:
        logger.handlers[:] = handlers
        logger.setLevel(level)
        logger.propagate = propagate


class Captured(logging.Handler):
    """Keeps the records it gets, from `level`"""

    def __init__(self, level: int = logging.NOTSET):
        super().__init__(level)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


# ================================================================================
# UvicornServer
# ================================================================================
async def _lifespan(receive, send) -> None:
    message = await receive()
    if message["type"] == "lifespan.startup":
        await send({"type": "lifespan.startup.complete"})
        message = await receive()
    if message["type"] == "lifespan.shutdown":
        await send({"type": "lifespan.shutdown.complete"})


async def empty_app(scope, receive, send) -> None:
    """ASGI application without anything to serve"""
    if scope["type"] == "lifespan":
        await _lifespan(receive, send)


def endless_app(stopping: threading.Event):
    """ASGI application whose response goes on until `stopping` is set, as the live logs of the web admin"""

    async def app(scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            await _lifespan(receive, send)
            return

        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"first", "more_body": True})
        await asyncio.to_thread(stopping.wait, 20)
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    return app


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def uvicorn_server(app, port: int, stopping: threading.Event | None = None, **options) -> UvicornServer:
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None, **options)
    return UvicornServer(config, stopping if stopping is not None else threading.Event())


def test_uvicorn_server_tells_once_it_serves():
    port = free_port()
    server = uvicorn_server(empty_app, port)
    told: list[bool] = []

    def on_started() -> None:
        told.append(server.started)
        with socket.create_connection(("127.0.0.1", port), timeout=5):
            pass  # its port is open by then
        server.should_exit = True

    server.on_started = on_started
    server.run()

    assert told == [True]


def test_uvicorn_server_whose_port_is_taken_exits_without_telling():
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        server = uvicorn_server(empty_app, taken.getsockname()[1])
        told: list[bool] = []
        server.on_started = lambda: told.append(True)

        with pytest.raises(SystemExit):
            server.run()

    assert told == []
    assert not server.started


def test_uvicorn_server_ends_the_endless_responses_when_it_stops(restored_loggers):
    """uvicorn waits for the requests in progress before stopping, then cuts them with errors in the logs"""
    port = free_port()
    stopping = threading.Event()
    server = uvicorn_server(endless_app(stopping), port, stopping, timeout_graceful_shutdown=30)
    uvicorn_errors = Captured(logging.ERROR)
    logging.getLogger("uvicorn.error").addHandler(uvicorn_errors)
    received: list[bytes] = []

    def client() -> None:
        with socket.create_connection(("127.0.0.1", port), timeout=10) as connection:
            connection.sendall(b"GET / HTTP/1.1\r\nHost: test\r\n\r\n")
            while b"first" not in b"".join(received):
                received.append(connection.recv(1024))
            server.should_exit = True  # while the response goes on
            while chunk := connection.recv(1024):  # until the server closes the connection
                received.append(chunk)

    def on_started() -> None:
        threading.Thread(target=client, daemon=True).start()

    server.on_started = on_started
    start = time.monotonic()
    server.run()

    assert stopping.is_set()
    assert time.monotonic() - start < 10  # not the 30 secs given to the requests in progress
    assert uvicorn_errors.records == []


# ================================================================================
# Logs of uvicorn
# ================================================================================


@pytest.fixture
def our_logs(restored_loggers) -> Captured:
    """Handler added to the "Pytre" logger, at the INFO level, after send_uvicorn_logs_to_ours(): as the Event Log
    handler of a service"""
    send_uvicorn_logs_to_ours()
    captured = Captured()
    ours = logging.getLogger(LOGGER_ROOT_NAME)
    ours.addHandler(captured)
    ours.setLevel(logging.INFO)
    return captured


def test_uvicorn_messages_reach_the_handlers_of_our_logs_added_after(our_logs):
    logging.getLogger("uvicorn.error").info("Uvicorn running on http://127.0.0.1:8000")

    [record] = our_logs.records
    assert (record.levelno, record.getMessage()) == (logging.INFO, "Uvicorn running on http://127.0.0.1:8000")


def test_uvicorn_messages_are_named_uvicorn_in_our_logs_whatever_their_level(our_logs):
    """uvicorn writes all of them as "uvicorn.error": an information shouldn't read as an error"""
    uvicorn_logger = logging.getLogger("uvicorn.error")
    other_handler = Captured()  # as a handler of uvicorn's own
    uvicorn_logger.addHandler(other_handler)

    uvicorn_logger.info("Started server process")
    uvicorn_logger.error("Exception in ASGI application")

    assert [record.name for record in our_logs.records] == [UVICORN_LOGGER_NAME, UVICORN_LOGGER_NAME]
    assert [record.name for record in other_handler.records] == ["uvicorn.error", "uvicorn.error"]


def test_uvicorn_messages_below_the_level_of_our_logs_are_left_out(our_logs):
    logging.getLogger(LOGGER_ROOT_NAME).setLevel(logging.WARNING)

    logging.getLogger("uvicorn.error").info("Started server process")
    logging.getLogger("uvicorn.error").error("Exception in ASGI application")

    assert [record.getMessage() for record in our_logs.records] == ["Exception in ASGI application"]


def test_uvicorn_messages_are_sent_once_even_if_sent_again(our_logs):
    send_uvicorn_logs_to_ours()

    logging.getLogger("uvicorn.error").info("Shutting down")

    assert len(our_logs.records) == 1
    assert sum(isinstance(h, _ToOurLogs) for h in logging.getLogger("uvicorn.error").handlers) == 1


def test_uvicorn_messages_reach_the_root_logger_once(our_logs):
    """Through our logs, as their own messages: not also straight from uvicorn's logger, a handler a library would add
    to the root logger would write them twice"""
    root_handler = Captured()
    logging.getLogger().addHandler(root_handler)
    try:
        logging.getLogger("uvicorn.error").info("Shutting down")
    finally:
        logging.getLogger().removeHandler(root_handler)

    assert len(our_logs.records) == 1
    assert len(root_handler.records) == 1


def test_uvicorn_access_log_config_keeps_our_handler(our_logs):
    """uvicorn applies it in the terminal: its default configuration would remove the handler of uvicorn.error"""
    config = uvicorn_access_log_config()

    logging.config.dictConfig(config)
    logging.getLogger("uvicorn.error").info("Application startup complete.")

    assert set(config["loggers"]) == {"uvicorn.access"}
    assert config["disable_existing_loggers"] is False
    assert len(our_logs.records) == 1
    assert logging.getLogger("uvicorn.access").handlers


def test_uvicorn_access_log_config_is_a_new_copy_each_time():
    """uvicorn may change the configuration given, e.g. its colors"""
    first = uvicorn_access_log_config()
    first["formatters"]["access"]["use_colors"] = True

    assert "use_colors" not in uvicorn_access_log_config()["formatters"]["access"]
