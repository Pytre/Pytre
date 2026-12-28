import logging
from dataclasses import dataclass
from multiprocessing import Event as proc_get_event, Process, Queue
from multiprocessing.synchronize import Event as ProcEvent
from queue import Empty as QueueIsEmpty
from threading import Lock, Thread

from Pytre_Core import i18n
from Pytre_Core.context import AppContext, AppMode, UserContext
from Pytre_Core.formats import CsvFormat
from Pytre_Core.i18n import Language
from Pytre_Core.sql_query.execution_msg import ExecResultMsg, ExecTaskMsg
from Pytre_Core.sql_query.log_utils import log as _log, set_log_queue
from Pytre_Core.sql_query.query import Query
from Pytre_Core.sql_query.query_execute import QueryExecute


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


@dataclass(frozen=True)
class ProcessConfig:
    """What the execution process shares with the interface, see ExecutionRunner"""

    language: Language  # of the interface: a new process starts in English otherwise
    queue_task: Queue
    queue_result: Queue
    stop_requested: ProcEvent
    cannot_stop: ProcEvent


@dataclass(frozen=True)
class ExecTaskCfg:
    """A query to execute, sent by the interface to the execution process, see ExecutionRunner.input_task()"""

    server_id: str
    query_data: dict  # the query, from Query.serialize()
    csv_format: CsvFormat  # the csv format its result is written in


class ExecutionRunner:
    """Runs the executions of the client in a process of their own, one at a time: the interface stays responsive,
    and an execution can be stopped, if need be by ending its process. The process is created at once and kept
    between executions: the tasks go to it through `queue_task`, its messages come back through `queue_result`
    (output, logs, result). `stop_requested` asks the task running to stop, `cannot_stop` tells it can't stop
    cleanly, e.g. a local query running on its SQL server."""

    def __init__(self, app_mode: AppMode, language: Language):
        self.process: Process | None = None
        self.queue_task: Queue = Queue()
        self.queue_result: Queue = Queue()
        self.stop_requested: ProcEvent = proc_get_event()
        self.cannot_stop: ProcEvent = proc_get_event()

        self._create_lock: Lock = Lock()

        self.creating_process: bool = False
        self.process_ready: bool = False
        self.task_killed: bool = False

        self.app_mode: AppMode = app_mode
        self.language: Language = language

        self.create_process()

    def create_process(self):
        """Creates the execution process in a thread, unless one is already being created or running, and returns at
        once: `process_ready` once the process said it's ready, ended if it didn't within 90 s"""

        def create():
            config = ProcessConfig(
                language=self.language,
                queue_task=self.queue_task,
                queue_result=self.queue_result,
                stop_requested=self.stop_requested,
                cannot_stop=self.cannot_stop,
            )

            self.process = Process(target=ExecutionProcess.run, args=(config, self.app_mode), daemon=True)
            self.process.start()

            try:
                if self.queue_result.get(timeout=90.0):  # long timeout: allows a slow init (network, antivirus, ...)
                    with self._create_lock:
                        self.process_ready = True
                    log("Execution process ready")
                else:
                    log("Execution process aborted: database access unavailable", logging.ERROR)
            except QueueIsEmpty:
                log("Execution process failed to initialize (timeout)", logging.WARNING)
                if self.process and self.process.is_alive():
                    log("Terminating stuck execution process...")
                    self.process.terminate()
                    self.process.join(timeout=2.0)
                    if self.process.is_alive():
                        self.process.kill()
            finally:
                with self._create_lock:
                    self.creating_process = False

        with self._create_lock:
            if self.creating_process:
                log("Execution process already being created")
                return
            elif self.process and self.process.is_alive():
                log("Execution process already exists and is alive")
                return

            self.process_ready = False
            self.creating_process = True

        log("Execution process initializing")
        Thread(target=create, daemon=True).start()

    def kill_and_restart(self):
        """Stops the task running by ending its process, see _end_process(), then creates another process for the
        next tasks. `task_killed` tells the interface the task was interrupted; the messages it left are dropped."""

        log("Execution task has been asked to stop")

        self._end_process()

        # flag task as killed
        with self._create_lock:
            self.task_killed = True

        # reset events and queues
        self.cannot_stop.clear()
        self.stop_requested.clear()
        for queue in (self.queue_result, self.queue_task):
            try:
                while True:
                    queue.get_nowait()
            except QueueIsEmpty:
                pass

        # recreate process
        self.create_process()

    def shutdown(self):
        """Ends the execution process as the app closes, without starting another one"""

        log("Stopping execution task, shutting down")
        self._end_process()

    def _end_process(self) -> None:
        """Ends the process running the execution task: if it can't stop cleanly, terminates it, then kills it if it's
        still running"""
        with self._create_lock:
            self.process_ready = False

        if not self.process:
            log("Error stopping the task: execution process doesn't exist", logging.WARNING)
        else:
            if not self.cannot_stop.is_set():
                log("Trying to stop task normally")
                self.stop_requested.set()
                self.queue_task.put((ExecTaskMsg.STOP, None))
                self.process.join(timeout=5.0)

            if self.process.is_alive():
                log("Trying to stop task by terminating execution process")
                self.process.terminate()  # SIGTERM
                self.process.join(timeout=2.0)

            if self.process.is_alive():
                log("Trying to stop task by killing execution process")
                self.process.kill()  # SIGKILL
                self.process.join()

            log("Task stopped")

    def input_task(self, task: ExecTaskCfg):
        """Sends the execution process `task`. Raises RuntimeError if the process isn't ready: still being created,
        or gone, then created again."""
        with self._create_lock:
            if self.creating_process:
                raise RuntimeError("Can't run the query task, execution process being created...")
            if not self.process_ready:
                raise RuntimeError("Can't run the query task, execution process not ready...")

        if not self.process or not self.process.is_alive():
            self.create_process()
            raise RuntimeError("Can't execute query, execution process not alive, recreating...")

        with self._create_lock:
            self.task_killed = False

        self.cannot_stop.clear()
        self.stop_requested.clear()
        self.queue_task.put((ExecTaskMsg.START, task))


class ExecutionProcess:
    """The execution process itself, see ExecutionRunner: executes the tasks it gets, one after the other, until told
    to end. Its logs go back to the interface through `queue_result`, with the messages of each task. When the client
    acts as its own server (hybrid mode), it opens the settings database itself, to find the servers and the users."""

    def __init__(self, config: ProcessConfig, app_mode: AppMode):
        set_log_queue(config.queue_result)
        i18n.activate_language(config.language)  # before the contexts: the interface's formats follow it
        self.queue_task: Queue = config.queue_task
        self.queue_result: Queue = config.queue_result
        self.stop_requested: ProcEvent = config.stop_requested
        self.cannot_stop: ProcEvent = config.cannot_stop
        self.app_ctx: AppContext = AppContext(mode=app_mode)
        self.user_ctx: UserContext = UserContext(self.app_ctx.users if self.app_ctx.acts_as_server else None)

    @classmethod
    def run(cls, config: ProcessConfig, app_mode: AppMode):
        """Entry point of the execution process, see ExecutionRunner.create_process()"""
        cls(config, app_mode)._serve()

    def _serve(self):
        """Tells the interface whether the process is ready, then executes the tasks of `queue_task` one at a time,
        until a STOP. Not ready, and ended at once, if the client acts as its own server and its settings database
        can't be opened."""

        if self.app_ctx.acts_as_server and self.app_ctx.kee.is_ko:
            log("Execution process aborting: database access to settings is broken", logging.ERROR)
            try:
                self.queue_result.put(False)
            except Exception as e:
                log(f"Execution process failed to signal not-ready state: {e}", logging.ERROR)
            return

        try:
            self.queue_result.put(True)
        except Exception as e:
            log(f"Execution process failed to signal ready state: {e}", logging.ERROR)
            return

        try:
            while True:
                msg_type, task = self.queue_task.get()
                if msg_type == ExecTaskMsg.STOP:
                    break
                elif msg_type == ExecTaskMsg.START:
                    self._execute_task(task)
        except Exception as e:
            log(f"Execution process unexpected error: {e}", logging.ERROR)
        finally:
            log("Execution process ending")

    def _execute_task(self, task: ExecTaskCfg):
        """Executes `task`: its output and logs go to `queue_result`, then its result, the number of rows extracted
        and the file. Always ends with DONE, after an ERROR if it failed unexpectedly."""
        try:
            self.queue_result.put((ExecResultMsg.PRINT, "Query task starting"))

            query: Query = Query.deserialize(self.app_ctx, self.user_ctx, task.query_data)

            query_execute: QueryExecute = QueryExecute(self.app_ctx, self.user_ctx, query=query)
            query_execute.queue = self.queue_result
            query_execute.stop_requested = self.stop_requested
            query_execute.cannot_stop = self.cannot_stop

            result = query_execute.execute(server_id=task.server_id, file_output=True, csv_format=task.csv_format)
            rows_number, output_file = result
            del query
            self.queue_result.put((ExecResultMsg.RESULT, (rows_number, output_file)))

            self.queue_result.put((ExecResultMsg.PRINT, "Query task ending"))
        except Exception as e:
            self.queue_result.put((ExecResultMsg.ERROR, str(e)))
        finally:
            self.queue_result.put((ExecResultMsg.DONE, None))
