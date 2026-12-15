"""
Tests for Pytre_Server/master_key.py
"""

import logging
from unittest.mock import Mock

import pytest

from Pytre_Core.users import Users
from Pytre_Server import master_key as master_key_module
from Pytre_Server.master_key import (
    clear_terminal,
    delete_master_key,
    delete_master_key_interactive,
    get_master_key,
    get_master_key_interactive,
    set_master_key,
    set_master_key_interactive,
    show_master_key_interactive,
)

SERVICE = "Pytre_Server"
USERNAME = "master_key"


@pytest.fixture(autouse=True)
def mock_subprocess_run(monkeypatch):
    """Prevents clear_terminal() from spawning a real subprocess during tests."""
    run = Mock()
    monkeypatch.setattr("Pytre_Server.master_key.subprocess.run", run)
    return run


@pytest.fixture(autouse=True)
def terminal_available(monkeypatch):
    """The input of pytest is no terminal: the prompts are answered in one unless a test says otherwise"""
    available = Mock(return_value=True)
    monkeypatch.setattr(master_key_module, "_terminal_available", available)
    return available


# ================================================================================
# get_master_key / set_master_key
# ================================================================================


@pytest.mark.unit
def test_get_master_key_returns_none_when_absent(fake_keyring):
    assert get_master_key() is None


@pytest.mark.unit
def test_get_master_key_returns_stored_value(fake_keyring):
    fake_keyring[(SERVICE, USERNAME)] = "s3cret"

    assert get_master_key() == "s3cret"


@pytest.mark.unit
def test_set_master_key_stores_a_real_password(fake_keyring):
    """Regression test: set_master_key() must accept a plain KeePass password, not just
    Fernet-shaped values - it must never try to build a Fernet cipher from it."""
    set_master_key("a real KeePass master password, not a Fernet key")

    assert fake_keyring[(SERVICE, USERNAME)] == "a real KeePass master password, not a Fernet key"


@pytest.mark.unit
def test_set_master_key_overwrites_existing_value(fake_keyring):
    fake_keyring[(SERVICE, USERNAME)] = "old-pwd"

    set_master_key("new-pwd")

    assert fake_keyring[(SERVICE, USERNAME)] == "new-pwd"


# ================================================================================
# delete_master_key
# ================================================================================


@pytest.mark.unit
def test_delete_master_key_removes_existing_entry(fake_keyring):
    fake_keyring[(SERVICE, USERNAME)] = "s3cret"

    delete_master_key()

    assert (SERVICE, USERNAME) not in fake_keyring


@pytest.mark.unit
def test_delete_master_key_is_a_noop_when_nothing_to_delete(fake_keyring):
    delete_master_key()  # must not raise


# ================================================================================
# delete_master_key_interactive
# ================================================================================


@pytest.mark.unit
def test_delete_interactive_deletes_when_confirmed(fake_keyring, monkeypatch):
    fake_keyring[(SERVICE, USERNAME)] = "s3cret"
    monkeypatch.setattr("builtins.input", Mock(return_value="y"))

    delete_master_key_interactive()

    assert (SERVICE, USERNAME) not in fake_keyring


@pytest.mark.unit
def test_delete_interactive_keeps_value_when_not_confirmed(fake_keyring, monkeypatch):
    fake_keyring[(SERVICE, USERNAME)] = "s3cret"
    monkeypatch.setattr("builtins.input", Mock(return_value="n"))

    delete_master_key_interactive()

    assert fake_keyring[(SERVICE, USERNAME)] == "s3cret"


@pytest.mark.unit
def test_delete_interactive_does_nothing_when_absent(fake_keyring, monkeypatch):
    prompt = Mock()
    monkeypatch.setattr("builtins.input", prompt)

    delete_master_key_interactive()

    assert not prompt.called  # never asks for confirmation if there's nothing to delete


# ================================================================================
# get_master_key_interactive
# ================================================================================


@pytest.mark.unit
def test_resolve_interactive_choice_1_generates_and_stores_a_password(fake_keyring, monkeypatch):
    monkeypatch.setattr("builtins.input", Mock(return_value="1"))

    result = get_master_key_interactive()

    assert result
    assert fake_keyring[(SERVICE, USERNAME)] == result


@pytest.mark.unit
def test_resolve_interactive_choice_2_prompts_for_password(fake_keyring, monkeypatch):
    inputs = iter(["2", "real-pwd", ""])  # third value answers clear_terminal()'s confirm prompt
    monkeypatch.setattr("builtins.input", lambda *_: next(inputs))

    result = get_master_key_interactive()

    assert result == "real-pwd"
    assert fake_keyring[(SERVICE, USERNAME)] == "real-pwd"


@pytest.mark.unit
def test_resolve_interactive_choice_2_empty_password_cancels(fake_keyring, monkeypatch):
    inputs = iter(["2", ""])
    monkeypatch.setattr("builtins.input", lambda *_: next(inputs))

    result = get_master_key_interactive()

    assert result is None
    assert (SERVICE, USERNAME) not in fake_keyring


@pytest.mark.unit
def test_resolve_interactive_choice_3_cancels(fake_keyring, monkeypatch):
    monkeypatch.setattr("builtins.input", Mock(return_value="3"))

    result = get_master_key_interactive()

    assert result is None
    assert (SERVICE, USERNAME) not in fake_keyring


@pytest.mark.unit
def test_resolve_interactive_unrecognized_choice_cancels(fake_keyring, monkeypatch):
    monkeypatch.setattr("builtins.input", Mock(return_value="garbage"))

    result = get_master_key_interactive()

    assert result is None
    assert (SERVICE, USERNAME) not in fake_keyring


@pytest.mark.unit
def test_resolve_interactive_success_clears_the_terminal(fake_keyring, monkeypatch, mock_subprocess_run):
    monkeypatch.setattr("builtins.input", Mock(return_value="1"))

    get_master_key_interactive()

    mock_subprocess_run.assert_called_once()


@pytest.mark.unit
def test_resolve_interactive_cancel_does_not_clear_the_terminal(fake_keyring, monkeypatch, mock_subprocess_run):
    monkeypatch.setattr("builtins.input", Mock(return_value="3"))

    get_master_key_interactive()

    assert not mock_subprocess_run.called


@pytest.mark.unit
def test_resolve_interactive_returns_the_stored_value_without_a_terminal(
    fake_keyring, monkeypatch, terminal_available
):
    fake_keyring[(SERVICE, USERNAME)] = "s3cret"
    terminal_available.return_value = False
    prompt = Mock()
    monkeypatch.setattr("builtins.input", prompt)

    assert get_master_key_interactive() == "s3cret"
    assert not prompt.called


@pytest.mark.unit
def test_resolve_interactive_without_a_terminal_stops_and_tells_how_to_store_it(
    fake_keyring, monkeypatch, caplog, terminal_available
):
    """A service has no terminal to ask in: nothing is asked or stored, the log names the account to store it for"""
    terminal_available.return_value = False
    prompt = Mock()
    monkeypatch.setattr("builtins.input", prompt)
    monkeypatch.setattr(Users, "get_current_username", staticmethod(lambda: "corp.example.com\\pytre"))

    with caplog.at_level(logging.ERROR):
        result = get_master_key_interactive()

    assert result is None
    assert not prompt.called
    assert (SERVICE, USERNAME) not in fake_keyring
    [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert "corp.example.com\\pytre" in record.getMessage()
    assert "--set-master-key" in record.getMessage()


@pytest.mark.unit
def test_resolve_interactive_never_asks_when_told_not_to(fake_keyring, monkeypatch, caplog, terminal_available):
    """A Windows service has a console no one sees: its input would wait forever"""
    terminal_available.return_value = True
    prompt = Mock()
    monkeypatch.setattr("builtins.input", prompt)

    with caplog.at_level(logging.ERROR):
        result = get_master_key_interactive(ask=False)

    assert result is None
    assert not prompt.called
    assert any("--set-master-key" in r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)


@pytest.mark.unit
def test_resolve_interactive_returns_the_stored_value_even_when_told_not_to_ask(fake_keyring):
    fake_keyring[(SERVICE, USERNAME)] = "s3cret"

    assert get_master_key_interactive(ask=False) == "s3cret"


@pytest.mark.unit
def test_resolve_interactive_closed_input_stops_and_tells_how_to_store_it(
    fake_keyring, monkeypatch, caplog, mock_subprocess_run
):
    """An input seen as a terminal but closed, e.g. NUL on Windows: same as no terminal, no traceback"""
    monkeypatch.setattr("builtins.input", Mock(side_effect=EOFError))

    with caplog.at_level(logging.ERROR):
        result = get_master_key_interactive()

    assert result is None
    assert (SERVICE, USERNAME) not in fake_keyring
    assert not mock_subprocess_run.called
    assert any("--set-master-key" in r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)


# ================================================================================
# _terminal_available
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(
    "stdin, expected",
    [
        pytest.param(None, False, id="no_input"),  # e.g. pythonw
        pytest.param(Mock(isatty=Mock(return_value=False)), False, id="redirected_input"),
        pytest.param(Mock(isatty=Mock(return_value=True)), True, id="terminal"),
    ],
)
def test_terminal_available(monkeypatch, stdin, expected):
    monkeypatch.undo()  # the real function, not the autouse fixture's one
    monkeypatch.setattr("sys.stdin", stdin)

    assert master_key_module._terminal_available() is expected


# ================================================================================
# clear_terminal
# ================================================================================


@pytest.mark.unit
def test_clear_terminal_prompts_when_confirm_is_true(monkeypatch, mock_subprocess_run):
    prompt = Mock(return_value="")
    monkeypatch.setattr("builtins.input", prompt)

    clear_terminal()

    prompt.assert_called_once()
    mock_subprocess_run.assert_called_once()


@pytest.mark.unit
def test_clear_terminal_skips_prompt_when_confirm_is_false(monkeypatch, mock_subprocess_run):
    prompt = Mock()
    monkeypatch.setattr("builtins.input", prompt)

    clear_terminal(confirm=False)

    assert not prompt.called
    mock_subprocess_run.assert_called_once()


@pytest.mark.unit
def test_clear_terminal_uses_cls_on_windows(monkeypatch, mock_subprocess_run):
    monkeypatch.setattr("Pytre_Server.master_key.os.name", "nt")

    clear_terminal(confirm=False)

    mock_subprocess_run.assert_called_once_with(["cmd", "/c", "cls"])


@pytest.mark.unit
def test_clear_terminal_uses_clear_on_non_windows(monkeypatch, mock_subprocess_run):
    monkeypatch.setattr("Pytre_Server.master_key.os.name", "posix")

    clear_terminal(confirm=False)

    mock_subprocess_run.assert_called_once_with(["clear"])


# ================================================================================
# show_master_key_interactive
# ================================================================================


@pytest.mark.unit
def test_show_interactive_prints_stored_value(fake_keyring, capsys):
    fake_keyring[(SERVICE, USERNAME)] = "s3cret"

    show_master_key_interactive()

    assert "s3cret" in capsys.readouterr().out


@pytest.mark.unit
def test_show_interactive_prints_message_when_absent(fake_keyring, capsys):
    show_master_key_interactive()

    assert "No master password" in capsys.readouterr().out


# ================================================================================
# set_master_key_interactive
# ================================================================================


@pytest.mark.unit
def test_set_interactive_stores_confirmed_value(fake_keyring, monkeypatch):
    inputs = iter(["new-pwd", "y"])
    monkeypatch.setattr("builtins.input", lambda *_: next(inputs))

    set_master_key_interactive()

    assert fake_keyring[(SERVICE, USERNAME)] == "new-pwd"


@pytest.mark.unit
def test_set_interactive_accepts_uppercase_confirmation(fake_keyring, monkeypatch):
    inputs = iter(["new-pwd", "Y"])
    monkeypatch.setattr("builtins.input", lambda *_: next(inputs))

    set_master_key_interactive()

    assert fake_keyring[(SERVICE, USERNAME)] == "new-pwd"


@pytest.mark.unit
def test_set_interactive_cancels_on_empty_value(fake_keyring, monkeypatch):
    monkeypatch.setattr("builtins.input", Mock(return_value=""))

    set_master_key_interactive()

    assert (SERVICE, USERNAME) not in fake_keyring


@pytest.mark.unit
def test_set_interactive_cancels_when_not_confirmed(fake_keyring, monkeypatch):
    inputs = iter(["new-pwd", "n"])
    monkeypatch.setattr("builtins.input", lambda *_: next(inputs))

    set_master_key_interactive()

    assert (SERVICE, USERNAME) not in fake_keyring
