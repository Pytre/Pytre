"""Execution of the selected query, seen from the main window: the query runs in the execution process, its
messages are read from the window's event loop, the elapsed time and the outcome are shown in the window"""

import logging
import tkinter as tk
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from queue import Queue as ThreadQueue
from threading import Thread
from tkinter import messagebox
from typing import Any, Protocol

from Pytre_Client.MsgDialog import MsgDialog
from Pytre_Client.remote_login import prompt_remote_credentials
from Pytre_Client.save_as import save_as
from Pytre_Client.sso_login import prompt_sso_login
from Pytre_Client.ui_utils_thread import tk_call_when_ready
from Pytre_Core import i18n, utils
from Pytre_Core.context import AppMode
from Pytre_Core.i18n import _, translated_msg
from Pytre_Core.logs_central import ClientDriven as CentralLogs
from Pytre_Core.remote_http import RemoteAuthError, RemoteError, RemoteSsoRequiredError
from Pytre_Core.sql_query.execution_msg import ExecResultMsg
from Pytre_Core.sql_query.execution_runner import ExecTaskCfg, ExecutionRunner
from Pytre_Core.sql_query.query import Query
from Pytre_Core.user_prefs import UserPrefs

TIMER_TAG = "timer_tag"  # tag of the elapsed time in the output area
TIMER_WAIT_SECS = 15  # the elapsed time is shown once the execution has lasted that long
PROCESS_WAIT_TRIES = 95  # 1 sec apart: the execution process should be created in 90 secs at most on a slow network
QUEUE_CHECK_MS = 100


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    utils.log(msg, level=level, sublogger=sublogger)


class ExecOutput(Protocol):
    """The output area of the main window, as an execution writes in it"""

    def output_msg(self, txt_message: str, start_pos: str = "1.0", end_pos: str = "end", tag: str = "") -> None: ...

    def output_is_empty(self) -> bool: ...

    def output_at_line_start(self) -> bool: ...

    def output_has_tag(self, tag: str) -> bool: ...


class QueryExecution:
    """The execution of a query at a time, in the execution process"""

    def __init__(
        self,
        parent: tk.Toplevel,
        app_mode: AppMode,
        output: ExecOutput,
        user_prefs: UserPrefs,
        lock_ui: Callable[[], None],
        unlock_ui: Callable[[], None],
        central_logs: Callable[[], CentralLogs | None],
    ) -> None:
        """`parent` the window the dialogs are shown over and whose event loop reads the messages,
        `output` its output area,
        `user_prefs` for the csv format of the result and the folder a copy of the extracted file is saved to,
        `lock_ui` / `unlock_ui` frame an execution,
        `central_logs` the central logs an execution is recorded in, if any."""
        self._parent: tk.Toplevel = parent
        self._output: ExecOutput = output
        self._user_prefs: UserPrefs = user_prefs
        self._lock_ui: Callable[[], None] = lock_ui
        self._unlock_ui: Callable[[], None] = unlock_ui
        self._central_logs: Callable[[], CentralLogs | None] = central_logs

        self._runner: ExecutionRunner = ExecutionRunner(app_mode, i18n.active_language())
        self._running: bool = False
        self._start_time: datetime | None = None
        self._timer_after_id: str | None = None
        self.rows_number: int = 0
        self.output_file: Path | None = None  # file extracted by the last execution

    # ------------------------------------------------------------------------------------------
    # Called by the window: start, stop and state of the execution
    # ------------------------------------------------------------------------------------------
    @property
    def is_running(self) -> bool:
        return self._running

    def start(self, server_id: str, query: Query) -> None:
        """Runs `query` on `server_id` once the execution process is ready, created first if needed"""
        self.rows_number = 0
        self.output_file = None
        self._start_time = None
        self._running = True

        log("UI - Execution starting")
        self._lock_ui()
        if query.remote_server is None:
            self._send_query(server_id, query)
        else:
            self._send_remote_query(server_id, query)

    def request_stop(self) -> None:
        """Asks the running execution to stop: done at the next check of its messages, or while waiting for the
        execution process"""
        self._runner.stop_requested.set()

    def shutdown(self) -> None:
        """Ends the execution process as the app closes. An execution running is given a few seconds to stop cleanly,
        e.g. to tell a remote server it stopped, see ExecutionRunner.shutdown(). Otherwise nothing is waited for."""
        if self._running:
            self._runner.shutdown()

    # ------------------------------------------------------------------------------------------
    # Sending the query to the execution process, after the sign-in a remote asks for
    # ------------------------------------------------------------------------------------------
    def _send_query(self, server_id: str, query: Query, try_counter: int = 0) -> None:
        """Sends `query` to the execution process once it's ready: creates it if needed, then tries again every
        second, giving up after PROCESS_WAIT_TRIES tries. A stop asked meanwhile ends the wait, nothing is killed."""
        # send the query to the execution process if it's ready
        try:
            if self._runner.process_ready:
                self._timer(stop=True)  # reset the timer started while the process was being created
                task = ExecTaskCfg(server_id, query.serialize(), self._user_prefs.csv_format)
                self._runner.input_task(task)
                self._check_queue()
                return
        except RuntimeError as e:
            log(f"Error while starting the query: {e}", logging.ERROR)

        if not self._runner.creating_process:
            self._runner.create_process()

        # otherwise wait for the process to be created
        if try_counter == 0:
            self._start_time = datetime.now()
            self._output.output_msg(_("Waiting for a new subprocess to be created..."), "end")
            self._timer(wait_in_sec=TIMER_WAIT_SECS)

        # ask to stop if the wait is unusually long
        if try_counter == PROCESS_WAIT_TRIES:
            msg = _("Failed! The subprocess doesn't seem to be available...\nThe query execution has been cancelled!")
            self._output.output_msg("\n" + msg, "end")
            self._runner.stop_requested.set()

        # stop if asked
        if self._runner.stop_requested.is_set():
            self._force_stop(kill_worker=False)
            return

        self._parent.after(1000, self._send_query, server_id, query, try_counter + 1)

    def _send_remote_query(self, server_id: str, query: Query) -> None:
        """Before a remote execution, in a thread: renews the session of the remote if it would end before the
        execution, see Remote.ensure_session() - the execution process only gets an access token, it can't renew
        anything. Then sends the query, or first offers the sign-in the remote asks for."""
        assert query.remote_server is not None
        remote = query.remote_server.remote
        result_queue: ThreadQueue = ThreadQueue()

        def worker() -> None:
            try:
                remote.ensure_session()
                result_queue.put((None,))
            except RemoteError as e:
                result_queue.put((e,))

        def end(error: RemoteError | None) -> None:
            if self._runner.stop_requested.is_set():
                self._force_stop(kill_worker=False)
            elif error is None:
                self._send_query(server_id, query)
            else:
                self._ask_for_remote_sign_in(server_id, query, error)

        Thread(target=worker, daemon=True).start()
        tk_call_when_ready(self._parent, result_queue, end)

    def _ask_for_remote_sign_in(self, server_id: str, query: Query, error: RemoteError) -> None:
        """Asks for the sign-in `error` calls for, a password or an SSO login, then checks the session again,
        or gives up for any other error, or if the user cancels"""
        assert query.remote_server is not None
        remote = query.remote_server.remote

        def check_again(signed_in: bool) -> None:
            if signed_in:
                self._send_remote_query(server_id, query)
            else:
                self._abort_remote_query(error)

        if isinstance(error, RemoteSsoRequiredError):
            prompt_sso_login(self._parent, remote, on_done=check_again)
        elif isinstance(error, RemoteAuthError):
            signed_in = prompt_remote_credentials(remote, self._parent)
            check_again(signed_in)
        else:
            self._abort_remote_query(error)

    def _abort_remote_query(self, error: RemoteError) -> None:
        """Ends an execution that couldn't start, its remote unable to give a session long enough"""
        log(f"UI - Execution aborted: {error}", logging.WARNING)
        msg = _("Execution cancelled, unable to connect to the remote:\n{error}").format(error=translated_msg(error))

        if not self._output.output_at_line_start():
            msg = "\n" + msg
        self._output.output_msg(msg, "end")

        self._unlock_ui()
        self._running = False

    # ------------------------------------------------------------------------------------------
    # Following the execution: timer and messages of the execution process
    # ------------------------------------------------------------------------------------------
    def _timer(self, stop: bool = False, wait_in_sec: int = 0) -> None:
        """Shows the time elapsed since _start_time at the end of the output, once it lasted `wait_in_sec`, updated
        every second. A single timer at a time: each call replaces the previous one, `stop` ends it."""

        elapsed = (datetime.now() - self._start_time).total_seconds() if self._start_time else 0
        timer_str = f" ({int(elapsed) // 60:02d}:{int(elapsed) % 60:02d})"

        # clear previous timer display
        if self._output.output_has_tag(TIMER_TAG):
            self._output.output_msg("", f"{TIMER_TAG}.first", f"{TIMER_TAG}.last")

        # cancel previous scheduled timer to avoid multiple timers
        if self._timer_after_id is not None:
            self._parent.after_cancel(self._timer_after_id)
            self._timer_after_id = None

        # stop timer if requested (no rescheduling)
        if stop:
            self._start_time = None
            return

        # display timer if wait time exceeded
        if elapsed >= wait_in_sec:
            self._output.output_msg(timer_str, "end-1c", "", TIMER_TAG)

        # schedule next timer update
        self._timer_after_id = self._parent.after(1000, self._timer, stop, wait_in_sec)

    def _check_queue(self) -> None:
        done: bool = False
        try:
            while not self._runner.queue_result.empty():
                msg_type, data = self._runner.queue_result.get_nowait()
                done = self._handle_queue_msg(msg_type, data) or done
        except Exception as e:
            log(f"Error reading queue: {e}", logging.ERROR)
            done = True

        if done:
            self._finish()
            return

        # stop asked while the execution isn't over yet
        if self._runner.stop_requested.is_set() and self._running:
            self._force_stop()
            return

        self._parent.after(QUEUE_CHECK_MS, self._check_queue)

    def _handle_queue_msg(self, msg_type: ExecResultMsg, data: Any) -> bool:
        """Handles a message of the execution process. Returns whether the execution is over."""
        if msg_type == ExecResultMsg.PRINT:
            log(data)
        elif msg_type == ExecResultMsg.UI_OUTPUT:
            log(data)
            if not self._output.output_is_empty():
                data = "\n" + data
            self._output.output_msg(data, "end")
        elif msg_type == ExecResultMsg.LOG:
            msg, level, sublogger = data
            log(msg, level, sublogger)
        elif msg_type == ExecResultMsg.START_TIMER:
            self._start_time = datetime.now()
            self._timer(wait_in_sec=TIMER_WAIT_SECS)
        elif msg_type == ExecResultMsg.STOP_TIMER:
            self._timer(stop=True)
        elif msg_type == ExecResultMsg.RESULT:
            self.rows_number, self.output_file = data
        elif msg_type == ExecResultMsg.ERROR:
            log(f"Unhandled error of the execution:\n{data}", level=logging.ERROR)
            self._output.output_msg(_("Unhandled error:\n{error}").format(error=data), "end")
        elif msg_type == ExecResultMsg.CENTRAL_LOG and (logs := self._central_logs()):
            logs.trigger_sync(**data)
        elif msg_type == ExecResultMsg.DONE:
            self._timer(stop=True)
            return True

        return False

    # ------------------------------------------------------------------------------------------
    # End of the execution
    # ------------------------------------------------------------------------------------------
    def _force_stop(self, kill_worker: bool = True) -> None:
        if kill_worker:
            self._runner.kill_and_restart()
        msg = datetime.now().strftime(self._user_prefs.display_format.datetime_format) + " - " + _("Query stopped")
        if not self._output.output_at_line_start():
            msg = "\n" + msg
        self._output.output_msg(msg, "end")
        self._finish()

    def _finish(self) -> None:
        self._timer(stop=True)
        self._unlock_ui()
        self._running = False
        log("UI - Execution ending")

        title = _("End of execution")
        if self._runner.task_killed:
            messagebox.showwarning(title, _("Execution stopped!"), parent=self._parent)
            return

        if self.rows_number == 0 or self.output_file is None:
            messagebox.showinfo(title, _("No data extracted!"), parent=self._parent)
            return

        # if rows extracted ask to open the file or to save a copy elsewhere
        open_txt, save_txt, cancel_txt = _("Open"), _("Save"), _("Cancel")  # the answer is the text of the button
        answer = MsgDialog.ask(
            title,
            _("The extracted file has been saved.\nDo you want to open it or save a copy elsewhere?"),
            buttons_txt=(open_txt, save_txt, cancel_txt),
            parent=self._parent,
        )

        # Open extraction
        if answer == open_txt:
            utils.startfile(self.output_file)
            return

        # Save a copy
        if answer == save_txt:
            file_copy = save_as(self._user_prefs, self._parent, self.output_file)

            title = _("Save file as")
            if not file_copy:
                return
            if not Path(file_copy).exists():
                messagebox.showerror(title, _("Error copying the file!"), parent=self._parent)
                return

            yes_txt, no_txt = _("Yes"), _("No")
            answer = MsgDialog.ask(
                title,
                _("The copy of the extracted file has been saved.\nDo you want to open it?"),
                buttons_txt=(yes_txt, no_txt),
                parent=self._parent,
            )
            if answer == yes_txt:
                utils.startfile(file_copy)
