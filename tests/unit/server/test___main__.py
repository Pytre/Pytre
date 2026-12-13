"""
Tests for Pytre_Server/__main__.py
"""

import argparse
import logging
import re
from pathlib import Path
from unittest.mock import Mock

import pytest

from Pytre_Server.__main__ import (
    create_parser,
    hash_password_interactive,
    main,
    pos_int,
    process_master_key_args,
    start_server,
)


@pytest.fixture(autouse=True)
def mock_logging_setup(monkeypatch):
    """Prevents real handlers from being attached to the shared "Pytre" logger during tests -
    setup_terminal_logging()/setup_file_logging() aren't idempotent (each call adds a new
    handler), so calling them for real here would leak state across the test session."""
    monkeypatch.setattr("Pytre_Server.__main__.setup_terminal_logging", Mock())
    monkeypatch.setattr("Pytre_Server.__main__.setup_file_logging", Mock())
    monkeypatch.setattr("Pytre_Server.__main__.setup_audit_file_logging", Mock())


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
# start_server
# ================================================================================


@pytest.mark.unit
def test_start_server_runs_uvicorn_with_resolved_master_key(monkeypatch):
    monkeypatch.setattr("Pytre_Server.__main__.get_master_key_interactive", Mock(return_value="s3cret"))
    create_app_mock = Mock(return_value="app")
    monkeypatch.setattr("Pytre_Server.__main__.create_app", create_app_mock)
    run = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.uvicorn.run", run)
    args = create_parser().parse_args(["--host", "0.0.0.0", "--port", "9000"])

    start_server(args)

    create_app_mock.assert_called_once_with(
        master_key="s3cret",
        batch_size=5000,
        max_concurrency_per_user=4,
        local_sign_in_port=None,
        log_buffer_mb=5,
        log_backups=1,
        log_file=None,
    )
    run.assert_called_once_with("app", host="0.0.0.0", port=9000, forwarded_allow_ips=None)


@pytest.mark.unit
def test_start_server_opens_the_local_sign_in_channel_of_its_port(monkeypatch):
    """The name of the channel comes from the port: the one uvicorn listens on, the clients reach the server on"""
    monkeypatch.setattr("Pytre_Server.__main__.get_master_key_interactive", Mock(return_value="s3cret"))
    create_app_mock = Mock(return_value="app")
    monkeypatch.setattr("Pytre_Server.__main__.create_app", create_app_mock)
    run = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.uvicorn.run", run)
    args = create_parser().parse_args(["--port", "9000", "--local-sign-in"])

    start_server(args)

    assert create_app_mock.call_args.kwargs["local_sign_in_port"] == 9000
    assert run.call_args.kwargs["port"] == 9000


@pytest.mark.unit
def test_start_server_forwards_log_file_to_create_app(monkeypatch):
    monkeypatch.setattr("Pytre_Server.__main__.get_master_key_interactive", Mock(return_value="s3cret"))
    create_app_mock = Mock(return_value="app")
    monkeypatch.setattr("Pytre_Server.__main__.create_app", create_app_mock)
    monkeypatch.setattr("Pytre_Server.__main__.uvicorn.run", Mock())
    args = create_parser().parse_args(["--log-file", "server.log"])

    start_server(args)

    assert str(create_app_mock.call_args.kwargs["log_file"]) == "server.log"


@pytest.mark.unit
def test_start_server_forwards_log_backups_to_create_app(monkeypatch):
    """The logs page is refilled from as many rotated files as the log file keeps."""
    monkeypatch.setattr("Pytre_Server.__main__.get_master_key_interactive", Mock(return_value="s3cret"))
    create_app_mock = Mock(return_value="app")
    monkeypatch.setattr("Pytre_Server.__main__.create_app", create_app_mock)
    monkeypatch.setattr("Pytre_Server.__main__.uvicorn.run", Mock())
    args = create_parser().parse_args(["--log-file", "server.log", "--log-backups", "4"])

    start_server(args)

    assert create_app_mock.call_args.kwargs["log_backups"] == 4


@pytest.mark.unit
def test_start_server_forwards_forwarded_allow_ips_to_uvicorn(monkeypatch):
    monkeypatch.setattr("Pytre_Server.__main__.get_master_key_interactive", Mock(return_value="s3cret"))
    monkeypatch.setattr("Pytre_Server.__main__.create_app", Mock(return_value="app"))
    run = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.uvicorn.run", run)
    args = create_parser().parse_args(["--forwarded-allow-ips", "10.0.0.5,10.0.0.6"])

    start_server(args)

    assert run.call_args.kwargs["forwarded_allow_ips"] == "10.0.0.5,10.0.0.6"


@pytest.mark.unit
def test_start_server_warns_on_wildcard_forwarded_allow_ips(monkeypatch):
    monkeypatch.setattr("Pytre_Server.__main__.get_master_key_interactive", Mock(return_value="s3cret"))
    monkeypatch.setattr("Pytre_Server.__main__.create_app", Mock(return_value="app"))
    monkeypatch.setattr("Pytre_Server.__main__.uvicorn.run", Mock())
    log_mock = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.log", log_mock)
    args = create_parser().parse_args(["--forwarded-allow-ips", "*"])

    start_server(args)

    assert log_mock.called
    assert log_mock.call_args.args[1] == logging.WARNING


@pytest.mark.unit
@pytest.mark.parametrize("cli_args", [[], ["--forwarded-allow-ips", "10.0.0.5"]])
def test_start_server_does_not_warn_without_wildcard(monkeypatch, cli_args):
    monkeypatch.setattr("Pytre_Server.__main__.get_master_key_interactive", Mock(return_value="s3cret"))
    monkeypatch.setattr("Pytre_Server.__main__.create_app", Mock(return_value="app"))
    monkeypatch.setattr("Pytre_Server.__main__.uvicorn.run", Mock())
    log_mock = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.log", log_mock)
    args = create_parser().parse_args(cli_args)

    start_server(args)

    assert not log_mock.called


@pytest.mark.unit
def test_start_server_cancelled_when_no_master_key(monkeypatch):
    monkeypatch.setattr("Pytre_Server.__main__.get_master_key_interactive", Mock(return_value=None))
    run = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.uvicorn.run", run)
    args = create_parser().parse_args([])

    start_server(args)

    assert not run.called


# ================================================================================
# main
# ================================================================================


@pytest.mark.unit
def test_main_dispatches_to_master_key_flag_and_skips_server_start(monkeypatch):
    monkeypatch.setattr("sys.argv", ["prog", "--show-master-key"])
    monkeypatch.setattr("Pytre_Server.__main__.show_master_key_interactive", Mock())
    start = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.start_server", start)

    main()

    assert not start.called


@pytest.mark.unit
def test_main_starts_server_when_no_master_key_flag(monkeypatch):
    monkeypatch.setattr("sys.argv", ["prog"])
    start = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.start_server", start)

    main()

    start.assert_called_once()


@pytest.mark.unit
def test_main_dispatches_to_hash_password_flag_and_skips_server_start(monkeypatch):
    monkeypatch.setattr("sys.argv", ["prog", "--hash-password"])
    monkeypatch.setattr("Pytre_Server.__main__.hash_password_interactive", Mock())
    start = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.start_server", start)

    main()

    assert not start.called


@pytest.mark.unit
def test_main_sets_up_the_log_file_with_its_size_and_number_of_rotated_files(monkeypatch):
    monkeypatch.setattr("sys.argv", ["prog", "--log-file", "server.log", "--log-max-mb", "20", "--log-backups", "5"])
    monkeypatch.setattr("Pytre_Server.__main__.start_server", Mock())
    setup_file_logging = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.setup_file_logging", setup_file_logging)

    main()

    setup_file_logging.assert_called_once_with(Path("server.log"), logging.INFO, 20, 5)


@pytest.mark.unit
def test_main_sets_up_the_audit_file_with_its_size_and_number_of_rotated_files(monkeypatch):
    argv = ["prog", "--audit-file", "audit.log", "--audit-max-mb", "50", "--audit-backups", "100"]
    monkeypatch.setattr("sys.argv", argv)
    monkeypatch.setattr("Pytre_Server.__main__.start_server", Mock())
    setup_audit = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.setup_audit_file_logging", setup_audit)

    main()

    setup_audit.assert_called_once_with(Path("audit.log"), 50, 100)


@pytest.mark.unit
def test_main_sets_up_no_audit_file_by_default(monkeypatch):
    monkeypatch.setattr("sys.argv", ["prog"])
    monkeypatch.setattr("Pytre_Server.__main__.start_server", Mock())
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
    monkeypatch.setattr("Pytre_Server.__main__.start_server", start)

    with pytest.raises(SystemExit):
        main()

    assert "--audit-file must be another file than --log-file" in capsys.readouterr().err
    assert not start.called


@pytest.mark.unit
def test_main_accepts_another_file_for_the_audit_events(monkeypatch):
    monkeypatch.setattr("sys.argv", ["prog", "--log-file", "server.log", "--audit-file", "audit.log"])
    start = Mock()
    monkeypatch.setattr("Pytre_Server.__main__.start_server", start)

    main()

    start.assert_called_once()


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
