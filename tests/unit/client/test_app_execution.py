"""
Tests for the execution of a query seen from the main window (Pytre_Client/app_execution.py). The execution process,
the window's event loop and its output area are faked: the scheduled calls are run one by one by the test, no window
is built and no process is started.
"""

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from queue import Queue
from typing import Any, cast
from unittest.mock import Mock

import pytest

import Pytre_Client.app_execution as app_execution_module
from Pytre_Client.app_execution import PROCESS_WAIT_TRIES, TIMER_TAG, QueryExecution
from Pytre_Core import i18n, utils
from Pytre_Core.context import AppMode
from Pytre_Core.formats import CsvFormat, DisplayFormat
from Pytre_Core.i18n import Language
from Pytre_Core.remote_http import RemoteAuthError, RemoteRequestError, RemoteSsoRequiredError
from Pytre_Core.sql_query.execution_msg import ExecResultMsg
from Pytre_Core.sql_query.execution_runner import ExecTaskCfg

pytestmark = pytest.mark.unit

EXTRACTED = Path("C:/Users/u/AppData/Local/Pytre/cache/Q1.csv")
USER_CSV_FORMAT = CsvFormat(delimiter="|", encoding="latin-1")  # the one of the user's preferences


class _FakeRunner:
    """Stands for ExecutionRunner: a process ready at once by default, the tasks it got recorded"""

    def __init__(self, app_mode: AppMode, language: Language) -> None:
        self.language = language
        self.process_ready = True
        self.creating_process = False
        self.queue_result: Queue = Queue()
        self.stop_requested = threading.Event()
        self.task_killed = False
        self.tasks: list[ExecTaskCfg] = []
        self.created = 0
        self.killed = 0
        self.shut_down = 0

    @property
    def sent(self) -> list[tuple[str, Any]]:
        """Server and query of the tasks got"""
        return [(task.server_id, task.query_data) for task in self.tasks]

    def input_task(self, task: ExecTaskCfg) -> None:
        self.task_killed = False
        self.stop_requested.clear()
        self.tasks.append(task)

    def create_process(self) -> None:
        self.created += 1
        self.creating_process = True

    def kill_and_restart(self) -> None:
        self.killed += 1
        self.task_killed = True

    def shutdown(self) -> None:
        self.shut_down += 1


class _FakeParent:
    """Stands for the window's event loop: the calls after() schedules wait until the test runs them"""

    def __init__(self) -> None:
        self.scheduled: dict[str, tuple[str, Callable, tuple]] = {}  # after id -> name of the method, method, args
        self._next_id = 0

    def after(self, _ms: int, func: Callable, *args: Any) -> str:
        self._next_id += 1
        after_id = f"after#{self._next_id}"
        self.scheduled[after_id] = (getattr(func, "__name__", ""), func, args)
        return after_id

    def after_cancel(self, after_id: str) -> None:
        self.scheduled.pop(after_id, None)

    def is_scheduled(self, name: str) -> bool:
        return any(scheduled_name == name for scheduled_name, _func, _args in self.scheduled.values())

    def run(self, name: str) -> None:
        """Runs the scheduled call of the method `name`, as the event loop would once its delay is over"""
        [after_id] = [key for key, (scheduled_name, _func, _args) in self.scheduled.items() if scheduled_name == name]
        _name, func, args = self.scheduled.pop(after_id)
        func(*args)


class _FakeOutput:
    """Stands for the output area: its text, the elapsed time shown under TIMER_TAG"""

    def __init__(self, text: str = "") -> None:
        self.text = text
        self.timer = ""

    def output_msg(self, txt_message: str, start_pos: str = "1.0", end_pos: str = "end", tag: str = "") -> None:
        if tag == TIMER_TAG:
            self.timer = txt_message
        elif start_pos == f"{TIMER_TAG}.first":
            self.timer = ""
        elif start_pos == "end":
            self.text += txt_message
        else:
            self.text = txt_message

    def output_is_empty(self) -> bool:
        return not self.text

    def output_at_line_start(self) -> bool:
        return not self.text or self.text.endswith("\n")

    def output_has_tag(self, tag: str) -> bool:
        return tag == TIMER_TAG and bool(self.timer)


def _local_query() -> Mock:
    """A query of a server of the settings database: executed without any remote session"""
    return Mock(remote_server=None, serialize=Mock(return_value="serialized query"))


@dataclass
class _Env:
    execution: QueryExecution
    runner: _FakeRunner
    parent: _FakeParent
    output: _FakeOutput
    lock_ui: Mock
    unlock_ui: Mock
    central_logs: Mock
    dialogs: Mock
    query: Mock = field(default_factory=lambda: _local_query())

    def send(self, msg_type: ExecResultMsg, data: Any = None) -> None:
        self.runner.queue_result.put((msg_type, data))

    def check(self) -> None:
        """The next check of the messages of the execution process"""
        self.parent.run("_check_queue")


@pytest.fixture
def env(monkeypatch) -> _Env:
    monkeypatch.setattr(app_execution_module, "ExecutionRunner", _FakeRunner)
    dialogs = Mock()
    monkeypatch.setattr(app_execution_module, "messagebox", dialogs.messagebox)
    monkeypatch.setattr(app_execution_module, "MsgDialog", dialogs.msg_dialog)
    monkeypatch.setattr(app_execution_module, "save_as", dialogs.save_as)
    monkeypatch.setattr(utils, "startfile", dialogs.startfile)

    parent, output, central_logs = _FakeParent(), _FakeOutput(), Mock()
    lock_ui, unlock_ui = Mock(), Mock()
    execution = QueryExecution(
        parent=cast(Any, parent),
        app_mode=AppMode.CLIENT,
        output=output,
        user_prefs=Mock(
            display_format=DisplayFormat(date_format="%d/%m/%Y", decimal_separator=","), csv_format=USER_CSV_FORMAT
        ),
        lock_ui=lock_ui,
        unlock_ui=unlock_ui,
        central_logs=lambda: central_logs,
    )
    runner = cast(_FakeRunner, execution._runner)
    return _Env(execution, runner, parent, output, lock_ui, unlock_ui, central_logs, dialogs)


def _run_to_the_end(env: _Env, rows: int = 0) -> None:
    """Starts the query, the process extracts `rows` rows then tells it's done"""
    env.execution.start("SRV1", env.query)
    if rows:
        env.send(ExecResultMsg.RESULT, (rows, EXTRACTED))
    env.send(ExecResultMsg.DONE)
    env.check()


# ================================================================================
# Start and end
# ================================================================================


def test_start_sends_the_query_to_a_ready_process_and_locks_the_ui(env):
    env.execution.start("SRV1", env.query)

    assert env.runner.sent == [("SRV1", "serialized query")]
    assert env.execution.is_running
    env.lock_ui.assert_called_once()
    assert env.parent.is_scheduled("_check_queue")


def test_the_task_sent_carries_the_csv_format_of_the_user(env):
    """The execution process doesn't read the preferences: the format chosen goes with the task"""
    env.execution.start("SRV1", env.query)

    assert [task.csv_format for task in env.runner.tasks] == [USER_CSV_FORMAT]


def test_done_ends_the_execution_and_unlocks_the_ui(env):
    _run_to_the_end(env, rows=12)

    assert not env.execution.is_running
    assert (env.execution.rows_number, env.execution.output_file) == (12, EXTRACTED)
    env.unlock_ui.assert_called_once()
    assert not env.parent.scheduled  # neither a check nor the timer left


def test_two_executions_in_a_row_both_run(env):
    """The second one finds the process ready: the timer is reset before anything was timed"""
    _run_to_the_end(env)
    _run_to_the_end(env)

    assert env.runner.sent == [("SRV1", "serialized query")] * 2
    assert not env.execution.is_running


def test_messages_after_done_are_still_handled(env):
    env.execution.start("SRV1", env.query)
    env.send(ExecResultMsg.DONE)
    env.send(ExecResultMsg.UI_OUTPUT, "last words")
    env.check()

    assert "last words" in env.output.text
    assert not env.execution.is_running


def test_a_message_that_cant_be_read_ends_the_execution(env):
    env.execution.start("SRV1", env.query)
    env.runner.queue_result = Mock(empty=Mock(return_value=False), get_nowait=Mock(side_effect=EOFError))

    env.check()

    assert not env.execution.is_running
    env.unlock_ui.assert_called_once()


# ================================================================================
# Messages of the execution process
# ================================================================================


@pytest.mark.parametrize("before, expected", [("", "rows read"), ("query started", "query started\nrows read")])
def test_an_output_goes_on_its_own_line_after_an_earlier_one(env, before, expected):
    env.output.text = before
    env.execution.start("SRV1", env.query)
    env.send(ExecResultMsg.UI_OUTPUT, "rows read")

    env.check()

    assert env.output.text == expected


def test_an_unhandled_error_of_the_process_is_shown(env):
    env.execution.start("SRV1", env.query)
    env.send(ExecResultMsg.ERROR, "Traceback ...")

    env.check()

    assert "Unhandled error:\nTraceback ..." in env.output.text


def test_a_log_message_of_the_process_is_logged_with_its_level_and_logger(env, monkeypatch):
    log = Mock()
    monkeypatch.setattr(app_execution_module, "log", log)
    env.execution.start("SRV1", env.query)
    env.send(ExecResultMsg.LOG, ("connected", 20, "Pytre_Core.sql_query"))

    env.check()

    log.assert_any_call("connected", 20, "Pytre_Core.sql_query")


def test_a_central_log_message_syncs_the_central_logs(env):
    env.execution.start("SRV1", env.query)
    env.send(ExecResultMsg.CENTRAL_LOG, {"entry_id": 7})

    env.check()

    env.central_logs.trigger_sync.assert_called_once_with(entry_id=7)


def test_the_timer_runs_between_start_timer_and_stop_timer(env):
    env.execution.start("SRV1", env.query)
    env.send(ExecResultMsg.START_TIMER)
    env.check()
    assert env.parent.is_scheduled("_timer")

    env.send(ExecResultMsg.STOP_TIMER)
    env.check()
    assert not env.parent.is_scheduled("_timer")


def test_the_elapsed_time_is_shown_once_the_wait_is_long_enough(env, monkeypatch):
    monkeypatch.setattr(app_execution_module, "TIMER_WAIT_SECS", 0)
    env.execution.start("SRV1", env.query)
    env.send(ExecResultMsg.START_TIMER)

    env.check()

    assert env.output.timer == " (00:00)"


# ================================================================================
# Stop
# ================================================================================


@pytest.mark.parametrize("before", ["partial", "partial\n"], ids=["mid-line", "line start"])
def test_a_stop_asked_kills_the_task_and_tells_it_on_its_own_line(env, before):
    env.execution.start("SRV1", env.query)
    env.output.text = before

    env.execution.request_stop()
    env.check()

    assert env.runner.killed == 1
    assert env.output.text.startswith("partial\n") and "\n\n" not in env.output.text
    assert env.output.text.endswith(" - Query stopped")
    assert not env.execution.is_running
    env.dialogs.messagebox.showwarning.assert_called_once()


def test_a_stop_is_dated_in_the_display_format(env):
    env.execution.start("SRV1", env.query)

    env.execution.request_stop()
    env.check()

    stamp = env.output.text.removesuffix(" - Query stopped").strip()
    assert datetime.strptime(stamp, "%d/%m/%Y %H:%M:%S")


def test_the_execution_process_gets_the_active_language(env, monkeypatch):
    """A process started by spawn begins in English: it's told the language of the interface"""
    monkeypatch.setattr(i18n, "_active", Language.FR)

    execution = QueryExecution(
        parent=cast(Any, env.parent),
        app_mode=AppMode.CLIENT,
        output=env.output,
        user_prefs=Mock(),
        lock_ui=Mock(),
        unlock_ui=Mock(),
        central_logs=lambda: None,
    )

    assert cast(_FakeRunner, execution._runner).language is Language.FR


def test_closing_the_app_during_an_execution_lets_it_stop_cleanly(env):
    """A remote execution then tells its server it stopped, instead of being cut off with the app"""
    env.execution.start("SRV1", env.query)

    env.execution.shutdown()

    assert env.runner.shut_down == 1


def test_closing_the_app_without_any_execution_waits_for_nothing(env):
    env.execution.shutdown()

    assert env.runner.shut_down == 0


# ================================================================================
# Waiting for the execution process
# ================================================================================


def test_a_query_waits_for_the_process_being_created(env):
    env.runner.process_ready = False
    env.execution.start("SRV1", env.query)

    assert env.runner.created == 1
    assert "Waiting for a new subprocess to be created..." in env.output.text
    assert env.parent.is_scheduled("_send_query")

    env.runner.process_ready, env.runner.creating_process = True, False
    env.parent.run("_send_query")

    assert env.runner.sent == [("SRV1", "serialized query")]


def test_a_stop_while_waiting_for_the_process_kills_nothing(env):
    env.runner.process_ready = False
    env.execution.start("SRV1", env.query)

    env.execution.request_stop()
    env.parent.run("_send_query")

    assert env.runner.killed == 0
    assert env.runner.sent == []
    assert not env.execution.is_running


def test_a_process_never_ready_cancels_the_query(env):
    env.runner.process_ready = False
    env.execution.start("SRV1", env.query)

    for _ in range(PROCESS_WAIT_TRIES):
        env.parent.run("_send_query")

    assert "The query execution has been cancelled!" in env.output.text
    assert env.runner.sent == []
    assert not env.execution.is_running


# ================================================================================
# Outcome
# ================================================================================


def test_no_extracted_row_is_told(env):
    _run_to_the_end(env, rows=0)

    env.dialogs.messagebox.showinfo.assert_called_once_with(
        "End of execution", "No data extracted!", parent=env.parent
    )


def test_the_extracted_file_can_be_opened(env):
    env.dialogs.msg_dialog.ask.return_value = "Open"

    _run_to_the_end(env, rows=12)

    env.dialogs.startfile.assert_called_once_with(EXTRACTED)


@pytest.mark.parametrize("answer, opened", [("Yes", True), ("No", False)])
def test_a_copy_of_the_extracted_file_can_be_saved_then_opened(env, tmp_path, answer, opened):
    copy = tmp_path / "copy.csv"
    copy.write_text("id\n1\n")
    env.dialogs.msg_dialog.ask.side_effect = ["Save", answer]
    env.dialogs.save_as.return_value = copy

    _run_to_the_end(env, rows=12)

    assert env.dialogs.startfile.called is opened
    if opened:
        env.dialogs.startfile.assert_called_once_with(copy)


def test_a_copy_that_was_not_written_is_an_error(env, tmp_path):
    env.dialogs.msg_dialog.ask.return_value = "Save"
    env.dialogs.save_as.return_value = tmp_path / "missing.csv"

    _run_to_the_end(env, rows=12)

    env.dialogs.messagebox.showerror.assert_called_once()
    env.dialogs.startfile.assert_not_called()


# ================================================================================
# Remote query: the session of its remote first
# ================================================================================


class _ThreadNow:
    """Stands for threading.Thread: runs its target at once, in the test's thread"""

    def __init__(self, target: Callable[[], None], daemon: bool = False) -> None:
        self._target = target

    def start(self) -> None:
        self._target()


@dataclass
class _Remote:
    env: _Env
    remote: Mock  # the Remote of the query, its ensure_session() the check
    prompt_credentials: Mock
    prompt_sso: Mock


@pytest.fixture
def remote_env(env, monkeypatch) -> _Remote:
    """`env` with a remote query, its check of the session run at once and the sign-ins faked"""
    monkeypatch.setattr(app_execution_module, "Thread", _ThreadNow)

    def call_now(_window: Any, result_queue: Queue, callback: Callable[..., None]) -> None:
        callback(*result_queue.get_nowait())

    monkeypatch.setattr(app_execution_module, "tk_call_when_ready", call_now)
    prompt_credentials, prompt_sso = Mock(), Mock()
    monkeypatch.setattr(app_execution_module, "prompt_remote_credentials", prompt_credentials)
    monkeypatch.setattr(app_execution_module, "prompt_sso_login", prompt_sso)

    remote = Mock()
    env.query = Mock(remote_server=Mock(remote=remote), serialize=Mock(return_value="serialized query"))
    return _Remote(env, remote, prompt_credentials, prompt_sso)


def _assert_aborted(env: _Env) -> None:
    assert env.runner.sent == []
    assert not env.execution.is_running
    env.unlock_ui.assert_called_once()
    assert "Execution cancelled" in env.output.text


def test_a_remote_query_is_sent_once_its_session_lasts(remote_env):
    env = remote_env.env

    env.execution.start("SRV1", env.query)

    remote_env.remote.ensure_session.assert_called_once()
    assert env.runner.sent == [("SRV1", "serialized query")]
    remote_env.prompt_credentials.assert_not_called()


def test_a_local_query_needs_no_session(remote_env):
    env = remote_env.env
    env.query = _local_query()

    env.execution.start("SRV1", env.query)

    remote_env.remote.ensure_session.assert_not_called()
    assert env.runner.sent == [("SRV1", "serialized query")]


def test_a_remote_query_asks_for_the_password_then_checks_the_session_again(remote_env):
    env = remote_env.env
    remote_env.remote.ensure_session.side_effect = [RemoteAuthError("session ends soon"), None]
    remote_env.prompt_credentials.return_value = True

    env.execution.start("SRV1", env.query)

    remote_env.prompt_credentials.assert_called_once_with(remote_env.remote, env.parent)
    assert remote_env.remote.ensure_session.call_count == 2
    assert env.runner.sent == [("SRV1", "serialized query")]


def test_a_remote_query_whose_sign_in_is_cancelled_is_aborted(remote_env):
    env = remote_env.env
    remote_env.remote.ensure_session.side_effect = RemoteAuthError("session ends soon")
    remote_env.prompt_credentials.return_value = False

    env.execution.start("SRV1", env.query)

    _assert_aborted(env)
    assert "session ends soon" in env.output.text


@pytest.mark.parametrize("signed_in", [True, False], ids=["signed in", "cancelled"])
def test_a_remote_query_asks_for_the_sso_login_when_its_remote_needs_it(remote_env, signed_in):
    env = remote_env.env
    remote_env.remote.ensure_session.side_effect = [RemoteSsoRequiredError("SSO session expired"), None]

    env.execution.start("SRV1", env.query)
    remote_env.prompt_sso.assert_called_once()
    on_done = remote_env.prompt_sso.call_args.kwargs["on_done"]
    on_done(signed_in)  # once the browser login is over

    if signed_in:
        assert env.runner.sent == [("SRV1", "serialized query")]
    else:
        _assert_aborted(env)


def test_a_remote_query_whose_remote_cant_be_reached_is_aborted_without_any_sign_in(remote_env):
    env = remote_env.env
    remote_env.remote.ensure_session.side_effect = RemoteRequestError("remote unreachable")

    env.execution.start("SRV1", env.query)

    _assert_aborted(env)
    remote_env.prompt_credentials.assert_not_called()
    remote_env.prompt_sso.assert_not_called()


def test_a_stop_during_the_check_of_the_session_sends_nothing(remote_env):
    env = remote_env.env
    remote_env.remote.ensure_session.side_effect = lambda: env.execution.request_stop()

    env.execution.start("SRV1", env.query)

    assert env.runner.sent == []
    assert env.runner.killed == 0  # nothing was sent to the process
    assert not env.execution.is_running
    assert "Query stopped" in env.output.text
