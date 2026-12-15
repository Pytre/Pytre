"""
Tests for Pytre_Server/__main__.py
"""

import argparse
import logging
import re
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from uvicorn.config import STARTUP_FAILURE

import Pytre_Server.__main__ as main_module
from Pytre_Core.utils import LOGGER_ROOT_NAME
from Pytre_Server.__main__ import (
    SERVICE_GRACEFUL_SHUTDOWN_SECS,
    create_parser,
    hash_password_interactive,
    main,
    pos_int,
    prepare_app,
    process_master_key_args,
    setup_logs,
    start_as_service,
    start_in_terminal,
)
from Pytre_Server.log_buffer import SEPARATOR_MESSAGE, LogBufferHandler
from Pytre_Server.uvicorn_server import UvicornServer, uvicorn_access_log_config
from Pytre_Server.windows_service import EventLogHandler
from Pytre_Server.windows_service_protocol import NotAServiceError

LOG_BUFFER = Mock(spec=LogBufferHandler)  # buffer of the web admin's logs given by main()

REAL_SETUP_FILE_LOGGING = main_module.setup_file_logging
REAL_SETUP_LOG_BUFFER = main_module.setup_log_buffer


def fake_app() -> SimpleNamespace:
    """What the server uses of the application of create_app(): the event set when it stops"""
    return SimpleNamespace(state=SimpleNamespace(server=SimpleNamespace(resources=SimpleNamespace(
        stopping=threading.Event()
    ))))  # fmt: skip


@pytest.fixture(autouse=True)
def mock_logging_setup(monkeypatch):
    """Prevents real handlers from being attached to the shared "Pytre" logger during tests -
    setup_terminal_logging()/setup_file_logging() aren't idempotent (each call adds a new
    handler), so calling them for real here would leak state across the test session.
    send_uvicorn_logs_to_ours() would change uvicorn's logger for the whole session too, and
    setup_log_buffer() would keep the first buffer, of a log file of a test, for the whole session."""
    monkeypatch.setattr("Pytre_Server.__main__.setup_terminal_logging", Mock())
    monkeypatch.setattr("Pytre_Server.__main__.setup_file_logging", Mock())
    monkeypatch.setattr("Pytre_Server.__main__.setup_audit_file_logging", Mock())
    monkeypatch.setattr("Pytre_Server.__main__.setup_log_buffer", Mock(return_value=LOG_BUFFER))
    monkeypatch.setattr("Pytre_Server.__main__.send_uvicorn_logs_to_ours", Mock())


# ================================================================================
# create_parser
# ================================================================================


@pytest.mark.unit
def test_master_key_flags_are_mutually_exclusive():
    parser = create_parser()

    with pytest.raises(SystemExit):
        parser.parse_args(["--show-master-key", "--set-master-key"])


@pytest.mark.unit
def test_master_key_flags_default_to_false():
    parser = create_parser()

    args = parser.parse_args([])

    assert args.show_master_key is False
    assert args.set_master_key is False
    assert args.delete_master_key is False


@pytest.mark.unit
def test_hash_password_flag_is_mutually_exclusive_with_master_key_flags():
    parser = create_parser()

    with pytest.raises(SystemExit):
        parser.parse_args(["--hash-password", "--show-master-key"])


@pytest.mark.unit
@pytest.mark.parametrize("action", ["--hash-password", "--show-master-key", "--set-master-key", "--delete-master-key"])
def test_service_flag_is_mutually_exclusive_with_the_actions(action):
    """An action would run instead of the service, waiting for an input no one can give"""
    with pytest.raises(SystemExit):
        create_parser().parse_args(["--service", action])


@pytest.mark.unit
def test_service_flag_goes_with_the_options_of_the_server():
    args = create_parser().parse_args(["--service", "--port", "9000", "--local-sign-in", "--log-file", "server.log"])

    assert (args.service, args.port, args.local_sign_in, args.log_file) == (True, 9000, True, Path("server.log"))
    assert create_parser().parse_args([]).service is False


@pytest.mark.unit
def test_forwarded_allow_ips_defaults_to_none():
    """None = leave uvicorn's own default ($FORWARDED_ALLOW_IPS or 127.0.0.1) untouched."""
    assert create_parser().parse_args([]).forwarded_allow_ips is None


@pytest.mark.unit
def test_forwarded_allow_ips_is_parsed():
    args = create_parser().parse_args(["--forwarded-allow-ips", "10.0.0.5"])

    assert args.forwarded_allow_ips == "10.0.0.5"


@pytest.mark.unit
def test_hash_password_flag_defaults_to_false():
    parser = create_parser()

    args = parser.parse_args([])

    assert args.hash_password is False


@pytest.mark.unit
def test_log_and_audit_options_defaults():
    args = create_parser().parse_args([])

    assert (args.log_file, args.log_max_mb, args.log_backups, args.log_buffer_mb) == (None, 5, 1, 5)
    assert (args.audit_file, args.audit_max_mb, args.audit_backups) == (None, 10, 20)


@pytest.mark.unit
def test_log_and_audit_options_are_parsed():
    args = create_parser().parse_args(
        [
            "--log-file", "server.log", "--log-max-mb", "20", "--log-backups", "5",
            "--audit-file", "audit.log", "--audit-max-mb", "50", "--audit-backups", "100",
        ]
    )  # fmt: skip

    assert (args.log_file, args.log_max_mb, args.log_backups) == (Path("server.log"), 20, 5)
    assert (args.audit_file, args.audit_max_mb, args.audit_backups) == (Path("audit.log"), 50, 100)


# ================================================================================
# pos_int
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(("value", "number"), [("1", 1), ("42", 42), (" 7 ", 7)])
def test_pos_int_accepts_a_whole_number_of_at_least_1(value, number):
    assert pos_int(value) == number


@pytest.mark.unit
@pytest.mark.parametrize(
    ("value", "error"),
    [
        ("0", "must be at least 1: 0"),
        ("-3", "must be at least 1: -3"),
        ("abc", "not a whole number"),
        ("1.5", "not a whole number"),
    ],
)
def test_pos_int_refuses_anything_else(value, error):
    with pytest.raises(argparse.ArgumentTypeError, match=error):
        pos_int(value)


POSITIVE_OPTIONS = [
    "--port",
    "--batch-size",
    "--max-concurrency-per-user",
    "--log-max-mb",
    "--log-backups",
    "--log-buffer-mb",
    "--audit-max-mb",
    "--audit-backups",
]


@pytest.mark.unit
@pytest.mark.parametrize("option", POSITIVE_OPTIONS)
@pytest.mark.parametrize("value", ["0", "-1"])
def test_options_refuse_zero_or_a_negative_value(option, value, capsys):
    with pytest.raises(SystemExit):
        create_parser().parse_args([option, value])

    assert f"argument {option}: must be at least 1" in capsys.readouterr().err


# ================================================================================
# process_master_key_args
# ================================================================================


@pytest.mark.unit
def test_process_master_key_args_show(monkeypatch):
    show = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.show_master_key_interactive", show)
    args = create_parser().parse_args(["--show-master-key"])

    result = process_master_key_args(args)

    assert result is True
    show.assert_called_once()


@pytest.mark.unit
def test_process_master_key_args_set(monkeypatch):
    set_key = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.set_master_key_interactive", set_key)
    args = create_parser().parse_args(["--set-master-key"])

    result = process_master_key_args(args)

    assert result is True
    set_key.assert_called_once()


@pytest.mark.unit
def test_process_master_key_args_delete(monkeypatch):
    delete = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.delete_master_key_interactive", delete)
    args = create_parser().parse_args(["--delete-master-key"])

    result = process_master_key_args(args)

    assert result is True
    delete.assert_called_once()


@pytest.mark.unit
def test_process_master_key_args_none(monkeypatch):
    show = Mock()
    set_key = Mock()
    delete = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.show_master_key_interactive", show)
    monkeypatch.setattr("Pytre_Server.__main__.set_master_key_interactive", set_key)
    monkeypatch.setattr("Pytre_Server.__main__.delete_master_key_interactive", delete)
    args = create_parser().parse_args([])

    result = process_master_key_args(args)

    assert result is False
    assert not show.called
    assert not set_key.called
    assert not delete.called


# ================================================================================
# hash_password_interactive
# ================================================================================


@pytest.mark.unit
def test_hash_password_interactive_prints_hash_on_matching_passwords(monkeypatch, capsys):
    inputs = iter(["s3cret", "s3cret"])
    monkeypatch.setattr("Pytre_Server.__main__.getpass.getpass", lambda *_: next(inputs))
    hash_mock = Mock(return_value="hashed-value")
    monkeypatch.setattr("Pytre_Server.__main__.hash_password", hash_mock)

    hash_password_interactive()

    hash_mock.assert_called_once_with("s3cret")
    assert "hashed-value" in capsys.readouterr().out


@pytest.mark.unit
def test_hash_password_interactive_cancels_on_mismatched_passwords(monkeypatch, capsys):
    inputs = iter(["s3cret", "different"])
    monkeypatch.setattr("Pytre_Server.__main__.getpass.getpass", lambda *_: next(inputs))
    hash_mock = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.hash_password", hash_mock)

    hash_password_interactive()

    assert not hash_mock.called
    assert "do not match" in capsys.readouterr().out


# ================================================================================
# prepare_app
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(("cli_args", "ask"), [([], True), (["--service"], False)])
def test_prepare_app_asks_for_the_master_password_only_in_a_terminal(monkeypatch, cli_args, ask):
    """A Windows service has a console no one sees: asking there would leave it starting forever"""
    get_master_key = Mock(return_value=None)
    monkeypatch.setattr("Pytre_Server.__main__.get_master_key_interactive", get_master_key)

    assert prepare_app(create_parser().parse_args(cli_args), LOG_BUFFER) is None

    get_master_key.assert_called_once_with(ask=ask)


# ================================================================================
# start_in_terminal
# ================================================================================


@pytest.fixture
def terminal_run(monkeypatch) -> SimpleNamespace:
    """start_in_terminal() with a stored master password, a fake application and a fake server, which starts then
    stops at once: the application, the mocks of create_app() and uvicorn's Config, the class of the server
    (`starts` and `raises` say how its run goes) and the servers made"""
    made: list = []

    class FakeServer:
        starts: bool = True
        raises: BaseException | None = None

        def __init__(self, config, stopping: threading.Event):
            self.config, self.stopping, self.started = config, stopping, False
            made.append(self)

        def run(self) -> None:
            self.started = self.starts
            if self.raises is not None:
                raise self.raises

    app = fake_app()
    create_app = Mock(return_value=app)
    config = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.get_master_key_interactive", Mock(return_value="s3cret"))
    monkeypatch.setattr("Pytre_Server.__main__.create_app", create_app)
    monkeypatch.setattr("Pytre_Server.__main__.uvicorn.Config", config)  # the real one would apply its logs config
    monkeypatch.setattr("Pytre_Server.__main__.UvicornServer", FakeServer)
    return SimpleNamespace(app=app, create_app=create_app, config=config, server_class=FakeServer, made=made)


@pytest.mark.unit
def test_start_in_terminal_runs_uvicorn_with_resolved_master_key(terminal_run):
    args = create_parser().parse_args(["--host", "0.0.0.0", "--port", "9000"])

    start_in_terminal(args, LOG_BUFFER)

    terminal_run.create_app.assert_called_once_with(
        master_key="s3cret",
        batch_size=5000,
        max_concurrency_per_user=4,
        local_sign_in_port=None,
        log_buffer=LOG_BUFFER,
    )
    terminal_run.config.assert_called_once_with(
        terminal_run.app, host="0.0.0.0", port=9000, forwarded_allow_ips=None, log_config=uvicorn_access_log_config()
    )
    [server] = terminal_run.made
    assert server.config is terminal_run.config.return_value
    assert server.started


@pytest.mark.unit
def test_start_in_terminal_ends_the_live_logs_when_the_server_stops(terminal_run):
    """The live logs of the web admin end when the event of the application's resources is set"""
    start_in_terminal(create_parser().parse_args([]), LOG_BUFFER)

    [server] = terminal_run.made
    assert server.stopping is terminal_run.app.state.server.resources.stopping


@pytest.mark.unit
def test_start_in_terminal_opens_the_local_sign_in_channel_of_its_port(terminal_run):
    """The name of the channel comes from the port: the one uvicorn listens on, the clients reach the server on"""
    start_in_terminal(create_parser().parse_args(["--port", "9000", "--local-sign-in"]), LOG_BUFFER)

    assert terminal_run.create_app.call_args.kwargs["local_sign_in_port"] == 9000
    assert terminal_run.config.call_args.kwargs["port"] == 9000


@pytest.mark.unit
def test_start_in_terminal_forwards_forwarded_allow_ips_to_uvicorn(terminal_run):
    start_in_terminal(create_parser().parse_args(["--forwarded-allow-ips", "10.0.0.5,10.0.0.6"]), LOG_BUFFER)

    assert terminal_run.config.call_args.kwargs["forwarded_allow_ips"] == "10.0.0.5,10.0.0.6"


@pytest.mark.unit
def test_start_in_terminal_warns_on_wildcard_forwarded_allow_ips(monkeypatch, terminal_run):
    log_mock = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.log", log_mock)

    start_in_terminal(create_parser().parse_args(["--forwarded-allow-ips", "*"]), LOG_BUFFER)

    assert log_mock.called
    assert log_mock.call_args.args[1] == logging.WARNING


@pytest.mark.unit
@pytest.mark.parametrize("cli_args", [[], ["--forwarded-allow-ips", "10.0.0.5"]])
def test_start_in_terminal_does_not_warn_without_wildcard(monkeypatch, terminal_run, cli_args):
    log_mock = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.log", log_mock)

    start_in_terminal(create_parser().parse_args(cli_args), LOG_BUFFER)

    assert not log_mock.called


@pytest.mark.unit
def test_start_in_terminal_cancelled_when_no_master_key(monkeypatch, terminal_run):
    monkeypatch.setattr("Pytre_Server.__main__.get_master_key_interactive", Mock(return_value=None))

    start_in_terminal(create_parser().parse_args([]), LOG_BUFFER)

    assert terminal_run.made == []


@pytest.mark.unit
def test_start_in_terminal_ends_quietly_on_ctrl_c(terminal_run):
    """uvicorn stops on Ctrl+C, then raises it again"""
    terminal_run.server_class.raises = KeyboardInterrupt()

    start_in_terminal(create_parser().parse_args([]), LOG_BUFFER)

    [server] = terminal_run.made
    assert server.started


@pytest.mark.unit
def test_start_in_terminal_exits_with_uvicorn_code_if_the_server_did_not_start(terminal_run):
    """E.g. the startup of the application failed: as uvicorn.run() does"""
    terminal_run.server_class.starts = False

    with pytest.raises(SystemExit) as exit_info:
        start_in_terminal(create_parser().parse_args([]), LOG_BUFFER)

    assert exit_info.value.code == STARTUP_FAILURE


# ================================================================================
# start_as_service
# ================================================================================


@pytest.fixture
def service_run(monkeypatch, pristine_pytre_logger):
    """start_as_service() with a fake Event Log and run_as_service() calling prepare() once: the mocks, and the
    server prepared in "server" once run"""
    event_log = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.EventLog", Mock(return_value=event_log))
    prepared: dict = {}

    def run_as_service(prepare, given_event_log):
        assert given_event_log is event_log
        prepared["server"] = prepare()

    run = Mock(side_effect=run_as_service)
    monkeypatch.setattr("Pytre_Server.__main__.run_as_service", run)
    prepare = Mock(return_value=fake_app())
    monkeypatch.setattr("Pytre_Server.__main__.prepare_app", prepare)
    return {"event_log": event_log, "run": run, "prepare_app": prepare, "prepared": prepared}


@pytest.mark.unit
def test_start_as_service_runs_the_server_made_from_the_options(service_run):
    args = create_parser().parse_args(
        ["--service", "--host", "0.0.0.0", "--port", "9000", "--forwarded-allow-ips", "10.0.0.5"]
    )

    start_as_service(args, LOG_BUFFER)

    service_run["prepare_app"].assert_called_once_with(args, LOG_BUFFER)
    app = service_run["prepare_app"].return_value
    server = service_run["prepared"]["server"]
    assert isinstance(server, UvicornServer)
    assert server.stopping is app.state.server.resources.stopping
    config = server.config
    assert (config.app, config.host, config.port, config.forwarded_allow_ips) == (app, "0.0.0.0", 9000, "10.0.0.5")
    assert config.log_config is None
    assert config.access_log is False
    assert config.timeout_graceful_shutdown == SERVICE_GRACEFUL_SHUTDOWN_SECS
    service_run["event_log"].close.assert_called_once()


@pytest.mark.unit
def test_start_as_service_sends_the_errors_to_the_event_log(service_run):
    start_as_service(create_parser().parse_args(["--service"]), LOG_BUFFER)

    handlers = [h for h in logging.getLogger(LOGGER_ROOT_NAME).handlers if isinstance(h, EventLogHandler)]
    assert len(handlers) == 1
    assert handlers[0]._event_log is service_run["event_log"]
    assert handlers[0].level == logging.ERROR


@pytest.mark.unit
def test_start_as_service_prepares_no_server_without_master_password(service_run):
    service_run["prepare_app"].return_value = None

    start_as_service(create_parser().parse_args(["--service"]), LOG_BUFFER)

    assert service_run["prepared"]["server"] is None


@pytest.mark.unit
def test_start_as_service_out_of_the_service_manager_exits_with_a_message(service_run):
    service_run["run"].side_effect = NotAServiceError("not started by the SCM")

    with pytest.raises(SystemExit) as exit_info:
        start_as_service(create_parser().parse_args(["--service"]), LOG_BUFFER)

    assert "--service is only for the Windows service manager" in str(exit_info.value.code)
    service_run["event_log"].close.assert_called_once()


# ================================================================================
# setup_logs
# ================================================================================


@pytest.mark.unit
def test_setup_logs_gives_the_buffer_of_the_web_admin_loaded_from_the_log_file(monkeypatch):
    """As many rotated files as the log file keeps"""
    setup_log_buffer = Mock(return_value=LOG_BUFFER)
    monkeypatch.setattr("Pytre_Server.__main__.setup_log_buffer", setup_log_buffer)
    args = create_parser().parse_args(["--log-file", "server.log", "--log-backups", "4", "--log-buffer-mb", "8"])

    assert setup_logs(args) is LOG_BUFFER

    setup_log_buffer.assert_called_once_with(8, 4, Path("server.log"))


@pytest.mark.unit
def test_setup_logs_loads_in_the_buffer_only_the_messages_of_the_previous_starts(
    monkeypatch, tmp_path, pristine_pytre_logger
):
    """A message of this start, such as the start of the service, comes after the separator of the logs page"""
    monkeypatch.setattr("Pytre_Server.__main__.setup_file_logging", REAL_SETUP_FILE_LOGGING)
    monkeypatch.setattr("Pytre_Server.__main__.setup_log_buffer", REAL_SETUP_LOG_BUFFER)
    log_file = tmp_path / "server.log"
    log_file.write_text("2026-12-15T10:00:00+01:00 - INFO - Pytre.test - previous start\n", encoding="utf-8")

    log_buffer = setup_logs(create_parser().parse_args(["--service", "--log-file", str(log_file)]))
    logging.getLogger(f"{LOGGER_ROOT_NAME}.test").info("Service 'Pytre_Server' starting")

    messages = [entry.message for entry in log_buffer.entries_since(0)]
    assert messages == ["previous start", SEPARATOR_MESSAGE, "Service 'Pytre_Server' starting"]


# ================================================================================
# main
# ================================================================================


@pytest.mark.unit
def test_main_dispatches_to_master_key_flag_and_skips_server_start(monkeypatch):
    monkeypatch.setattr("sys.argv", ["prog", "--show-master-key"])
    monkeypatch.setattr("Pytre_Server.__main__.show_master_key_interactive", Mock())
    start = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.start_in_terminal", start)

    main()

    assert not start.called


@pytest.mark.unit
def test_main_starts_server_when_no_master_key_flag(monkeypatch):
    monkeypatch.setattr("sys.argv", ["prog"])
    start = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.start_in_terminal", start)

    main()

    start.assert_called_once()


@pytest.mark.unit
def test_main_dispatches_to_hash_password_flag_and_skips_server_start(monkeypatch):
    monkeypatch.setattr("sys.argv", ["prog", "--hash-password"])
    monkeypatch.setattr("Pytre_Server.__main__.hash_password_interactive", Mock())
    start = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.start_in_terminal", start)

    main()

    assert not start.called


@pytest.mark.unit
def test_main_sets_up_the_log_file_with_its_size_and_number_of_rotated_files(monkeypatch):
    monkeypatch.setattr("sys.argv", ["prog", "--log-file", "server.log", "--log-max-mb", "20", "--log-backups", "5"])
    monkeypatch.setattr("Pytre_Server.__main__.start_in_terminal", Mock())
    setup_file_logging = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.setup_file_logging", setup_file_logging)

    main()

    setup_file_logging.assert_called_once_with(Path("server.log"), logging.INFO, 20, 5)


@pytest.mark.unit
def test_main_sets_up_the_audit_file_with_its_size_and_number_of_rotated_files(monkeypatch):
    argv = ["prog", "--audit-file", "audit.log", "--audit-max-mb", "50", "--audit-backups", "100"]
    monkeypatch.setattr("sys.argv", argv)
    monkeypatch.setattr("Pytre_Server.__main__.start_in_terminal", Mock())
    setup_audit = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.setup_audit_file_logging", setup_audit)

    main()

    setup_audit.assert_called_once_with(Path("audit.log"), 50, 100)


@pytest.mark.unit
def test_main_sets_up_no_audit_file_by_default(monkeypatch):
    monkeypatch.setattr("sys.argv", ["prog"])
    monkeypatch.setattr("Pytre_Server.__main__.start_in_terminal", Mock())
    setup_audit = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.setup_audit_file_logging", setup_audit)

    main()

    assert not setup_audit.called


@pytest.mark.unit
@pytest.mark.parametrize("audit_file", ["server.log", "logs/../server.log", "./server.log"])
def test_main_refuses_the_same_file_for_the_logs_and_the_audit_events(monkeypatch, capsys, audit_file):
    """Two handlers rotating one file would rename it under each other."""
    monkeypatch.setattr("sys.argv", ["prog", "--log-file", "server.log", "--audit-file", audit_file])
    start = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.start_in_terminal", start)

    with pytest.raises(SystemExit):
        main()

    assert "--audit-file must be another file than --log-file" in capsys.readouterr().err
    assert not start.called


@pytest.mark.unit
def test_main_accepts_another_file_for_the_audit_events(monkeypatch):
    monkeypatch.setattr("sys.argv", ["prog", "--log-file", "server.log", "--audit-file", "audit.log"])
    start = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.start_in_terminal", start)

    main()

    start.assert_called_once()


@pytest.fixture
def main_steps(monkeypatch, tmp_path) -> Mock:
    """Mocks of the steps of main(), attached to one parent to check their order. Its working directory is
    `tmp_path` as a service."""
    steps = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.get_install_folder", Mock(return_value=tmp_path))
    monkeypatch.setattr("Pytre_Server.__main__.os.chdir", steps.chdir)
    for name in (
        "setup_terminal_logging",
        "setup_file_logging",
        "setup_audit_file_logging",
        "setup_log_buffer",
        "send_uvicorn_logs_to_ours",
        "start_in_terminal",
        "start_as_service",
    ):
        monkeypatch.setattr(f"Pytre_Server.__main__.{name}", getattr(steps, name))
    return steps


@pytest.mark.unit
def test_main_starts_the_service_in_the_install_folder_with_service_flag(monkeypatch, tmp_path, main_steps):
    """The service manager starts it in System32: the relative paths of the options are read from the install folder.
    The buffer of the web admin's logs after the handlers, which get its warnings, before any other step."""
    monkeypatch.setattr("sys.platform", "win32")
    monkeypatch.setattr("sys.argv", ["prog", "--service", "--log-file", "server.log", "--audit-file", "audit.log"])

    main()

    assert [step[0] for step in main_steps.mock_calls] == [
        "chdir",
        "setup_file_logging",
        "setup_audit_file_logging",
        "setup_log_buffer",
        "send_uvicorn_logs_to_ours",
        "start_as_service",
    ]
    assert main_steps.mock_calls[0] == call.chdir(tmp_path)
    assert main_steps.start_as_service.call_args.args[1] is main_steps.setup_log_buffer.return_value


@pytest.mark.unit
def test_main_in_a_terminal_stays_in_the_working_directory(monkeypatch, main_steps):
    monkeypatch.setattr("sys.argv", ["prog"])

    main()

    assert [step[0] for step in main_steps.mock_calls] == [
        "setup_terminal_logging",
        "setup_log_buffer",
        "send_uvicorn_logs_to_ours",
        "start_in_terminal",
    ]
    assert main_steps.start_in_terminal.call_args.args[1] is main_steps.setup_log_buffer.return_value


@pytest.mark.unit
@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_main_refuses_the_service_flag_out_of_windows(monkeypatch, capsys, main_steps, platform):
    monkeypatch.setattr("sys.platform", platform)
    monkeypatch.setattr("sys.argv", ["prog", "--service"])

    with pytest.raises(SystemExit):
        main()

    assert "--service is only available on Windows" in capsys.readouterr().err
    assert main_steps.mock_calls == []


# ================================================================================
# Consistency with the server documentation
# ================================================================================

SERVER_DOC = Path(__file__).resolve().parents[3] / "docs" / "server.md"


def documented_server_options() -> dict[str, list[str]]:
    """Rows of the tables of the "Server options" section of docs/server.md: option -> its other cells"""
    doc = SERVER_DOC.read_text(encoding="utf-8")
    section = doc.split("\n## Server options\n", 1)[1].split("\n## ", 1)[0]

    rows: dict[str, list[str]] = {}
    for line in section.splitlines():
        match = re.match(r"^\| `(--[\w-]+)` \|(.*)\|$", line.strip())
        if match:
            rows[match[1]] = [cell.strip() for cell in match[2].split("|")]
    return rows


def parser_options() -> dict[str, argparse.Action]:
    return {
        option: action
        for action in create_parser()._actions
        for option in action.option_strings
        if option.startswith("--") and option != "--help"
    }


@pytest.mark.unit
def test_server_doc_lists_every_server_option_and_no_other():
    assert set(documented_server_options()) == set(parser_options())


@pytest.mark.unit
def test_server_doc_gives_the_default_value_of_the_server_options():
    """Commands have no default, and a None default is computed elsewhere (uvicorn's for --forwarded-allow-ips)"""
    rows = documented_server_options()

    for option, action in parser_options().items():
        if action.default not in (None, False):
            assert rows[option][0] == f"`{action.default}`", option
