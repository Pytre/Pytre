import argparse
import contextlib
import getpass
import logging
import os
import sys
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI
from uvicorn.config import STARTUP_FAILURE

from Pytre_Core.app_folders import get_install_folder
from Pytre_Core.users import hash_password
from Pytre_Core.utils import LOGGER_ROOT_NAME, log as _log
from Pytre_Server.app import create_app
from Pytre_Server.log_buffer import BUFFER_MAX_SIZE_MB, LogBufferHandler, setup_log_buffer
from Pytre_Server.logs import (
    AUDIT_BACKUP_COUNT,
    AUDIT_MAX_SIZE_MB,
    LOG_BACKUP_COUNT,
    LOG_MAX_SIZE_MB,
    setup_audit_file_logging,
    setup_file_logging,
    setup_terminal_logging,
)
from Pytre_Server.master_key import (
    delete_master_key_interactive,
    get_master_key_interactive,
    set_master_key_interactive,
    show_master_key_interactive,
)
from Pytre_Server.uvicorn_server import UvicornServer, send_uvicorn_logs_to_ours, uvicorn_access_log_config
from Pytre_Server.windows_service import EventLog, EventLogHandler, run_as_service
from Pytre_Server.windows_service_protocol import NotAServiceError

SERVICE_GRACEFUL_SHUTDOWN_SECS: int = 10  # requests in progress are cut after it when the service stops


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


# ------------------------------------------------------------------------------------------
# Command line
# ------------------------------------------------------------------------------------------
def pos_int(value: str) -> int:
    """argparse type of a whole number of at least 1"""
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {value!r}") from None
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1: {number}")
    return number


def create_parser() -> argparse.ArgumentParser:
    """Create and return an argument parser"""
    parser = argparse.ArgumentParser(description="Pytre Server")

    # fmt: off
    # ruff: disable[E501] - one line per option, its help included
    parser.add_argument("--host", default="127.0.0.1", help="Address to bind the server to (0.0.0.0 for any)")
    parser.add_argument("--port", type=pos_int, default=8000, help="Port to run the server on (default %(default)s)")
    parser.add_argument("--forwarded-allow-ips", default=None, help="Comma-separated IPs of reverse proxies whose X-Forwarded-* headers are trusted "
                                                                    "(default: uvicorn's, i.e. $FORWARDED_ALLOW_IPS or 127.0.0.1). Never use '*' "
                                                                    "unless the server is reachable only through the proxy.")
    parser.add_argument("--local-sign-in", action="store_true", help="Let the clients running on this machine sign in to the accounts of type Local, "
                                                                     "without any password (disabled by default)")

    parser.add_argument("--batch-size", type=pos_int, default=5000, help="Rows sent per batch of a query result (default %(default)s)")
    parser.add_argument("--max-concurrency-per-user", type=pos_int, default=4, help="Max concurrent requests per user (default %(default)s)")

    parser.add_argument("--log-file", type=Path, default=None, help="File to log messages to (disabled by default)")
    parser.add_argument("--log-max-mb", type=pos_int, default=LOG_MAX_SIZE_MB, help="Size in MB of the log file before it rotates (default %(default)s)")
    parser.add_argument("--log-backups", type=pos_int, default=LOG_BACKUP_COUNT, help="Rotated log files kept (default %(default)s)")

    parser.add_argument("--log-buffer-mb", type=pos_int, default=BUFFER_MAX_SIZE_MB, help="Size in MB of the logs kept in memory for the web admin (default %(default)s)")

    parser.add_argument("--audit-file", type=Path, default=None, help="File to log the audit events to, one JSON object per line (disabled by default)")
    parser.add_argument("--audit-max-mb", type=pos_int, default=AUDIT_MAX_SIZE_MB, help="Size in MB of the audit file before it rotates (default %(default)s)")
    parser.add_argument("--audit-backups", type=pos_int, default=AUDIT_BACKUP_COUNT, help="Rotated audit files kept (default %(default)s)")

    action_group = parser.add_mutually_exclusive_group()
    action_group.add_argument("--service", action="store_true", help="Run as a Windows service: only for the service manager, see documentation")
    action_group.add_argument("--hash-password", action="store_true", help="Prompt for a password and print its hash")
    action_group.add_argument("--show-master-key", action="store_true", help="Print stored master password")
    action_group.add_argument("--set-master-key", action="store_true", help="Prompt for a new master password")
    action_group.add_argument("--delete-master-key", action="store_true", help="Delete stored master password")
    # ruff: enable[E501]
    # fmt: on

    return parser


# ------------------------------------------------------------------------------------------
# Actions
# ------------------------------------------------------------------------------------------
def hash_password_interactive() -> None:
    """Prompt (masked, twice for confirmation) for a password and print its Argon2 hash."""
    password = getpass.getpass("Password: ")
    confirm = getpass.getpass("Confirm password: ")

    if password != confirm:
        print("Passwords do not match, cancelling...")
        return

    print(hash_password(password))


def process_master_key_args(args: argparse.Namespace) -> bool:
    """Process any master-key arg. Return True if any."""
    if args.show_master_key:
        show_master_key_interactive()
        return True

    if args.set_master_key:
        set_master_key_interactive()
        return True

    if args.delete_master_key:
        delete_master_key_interactive()
        return True

    return False


# ------------------------------------------------------------------------------------------
# Create server and start it
# ------------------------------------------------------------------------------------------
def start_in_terminal(args: argparse.Namespace, log_buffer: LogBufferHandler):
    """Retrieve master_key, prompting user if not stored, and run the server until Ctrl+C. Exits with uvicorn's
    code if it couldn't start."""
    app = prepare_app(args, log_buffer)
    if app is None:
        return

    server = prepare_server(args, app, log_config=uvicorn_access_log_config())
    with contextlib.suppress(KeyboardInterrupt):  # uvicorn raises the Ctrl+C again once stopped
        server.run()

    if not server.started:  # e.g. the startup of the application failed
        sys.exit(STARTUP_FAILURE)


def start_as_service(args: argparse.Namespace, log_buffer: LogBufferHandler) -> None:
    """Runs the server as a Windows service, see windows_service.py. Exits with a message if the process wasn't
    started by the service manager."""
    event_log = EventLog()
    logging.getLogger(LOGGER_ROOT_NAME).addHandler(EventLogHandler(event_log))

    def prepare() -> UvicornServer | None:
        app = prepare_app(args, log_buffer)
        if app is None:
            return None

        return prepare_server(
            args,
            app,
            log_config=None,  # its messages go to the server's logs, see send_uvicorn_logs_to_ours()
            access_log=False,
            timeout_graceful_shutdown=SERVICE_GRACEFUL_SHUTDOWN_SECS,
        )

    try:
        run_as_service(prepare, event_log)
    except NotAServiceError:
        sys.exit("--service is only for the Windows service manager, see documentation")
    finally:
        event_log.close()


def prepare_app(args: argparse.Namespace, log_buffer: LogBufferHandler) -> FastAPI | None:
    """The application of the server, its master password retrieved, asked in the terminal if not stored (never for
    a service), its web admin showing the logs of `log_buffer`. None if there's no master password, having said why."""

    master_key: str | None = get_master_key_interactive(ask=not args.service)
    if master_key is None:
        print("Startup cancelled: no master password configured.")
        return None

    if args.forwarded_allow_ips and "*" in args.forwarded_allow_ips:
        log(
            "--forwarded-allow-ips '*': any client reaching this server directly can forge X-Forwarded-For "
            "(and pass as loopback/another IP) - make sure it is only reachable through the proxy",
            logging.WARNING,
        )

    return create_app(
        master_key=master_key,
        batch_size=args.batch_size,
        max_concurrency_per_user=args.max_concurrency_per_user,
        local_sign_in_port=args.port if args.local_sign_in else None,
        log_buffer=log_buffer,
    )


def prepare_server(args: argparse.Namespace, app: FastAPI, **options: Any) -> UvicornServer:
    """uvicorn's server of `app` at the address of the options, with uvicorn's `options` (logs, stop...)"""
    config = uvicorn.Config(
        app,
        host=args.host,
        port=args.port,
        forwarded_allow_ips=args.forwarded_allow_ips,
        **options,
    )
    return UvicornServer(config, stopping=app.state.server.resources.stopping)


# ------------------------------------------------------------------------------------------
# Logs of the server
# ------------------------------------------------------------------------------------------
def setup_logs(args: argparse.Namespace) -> LogBufferHandler:
    """Sets up the server's logs after the options, uvicorn's messages included.
    Returns the buffer of the web admin's logs."""
    if not args.service:  # only when not a service since it has no terminal: its errors go to the Event Log
        setup_terminal_logging(level=logging.INFO)
    if args.log_file is not None:
        setup_file_logging(args.log_file, logging.INFO, args.log_max_mb, args.log_backups)
    if args.audit_file is not None:
        setup_audit_file_logging(args.audit_file, args.audit_max_mb, args.audit_backups)

    # setup_log_buffer after the handlers, so they get its warnings if the log file can't be read,
    # and before any message of this start: it loads from the log file only the messages of the previous ones
    log_buffer = setup_log_buffer(args.log_buffer_mb, args.log_backups, args.log_file)

    send_uvicorn_logs_to_ours()

    return log_buffer


# ------------------------------------------------------------------------------------------
# Startup orchestration
# ------------------------------------------------------------------------------------------
def main() -> None:
    parser = create_parser()
    args = parser.parse_args()

    if args.service:
        if sys.platform != "win32":
            parser.error("--service is only available on Windows")
        os.chdir(get_install_folder())  # the service manager starts it in System32: relative paths of the options

    if (
        args.audit_file is not None
        and args.log_file is not None
        and Path(args.audit_file).resolve() == Path(args.log_file).resolve()
    ):
        parser.error("--audit-file must be another file than --log-file")

    if args.hash_password:
        hash_password_interactive()
        return

    if process_master_key_args(args):  # return True if any
        return

    log_buffer = setup_logs(args)

    # starting the server
    if args.service:
        start_as_service(args, log_buffer)
    else:
        start_in_terminal(args, log_buffer)


if __name__ == "__main__":
    main()
