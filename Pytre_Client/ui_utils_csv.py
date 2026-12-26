import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass
from queue import Queue
from threading import Thread
from tkinter import messagebox

from Pytre_Client.MsgOverlay import MsgOverlay
from Pytre_Client.ui_utils_thread import tk_call_when_ready
from Pytre_Core.i18n import _, translated_msg


@dataclass(frozen=True)
class CsvTaskConfig:
    """Configuration of a CSV operation (import or export) run in the background, with a loading overlay and the UI
    locked while it runs.

    csv_process_fn takes no argument and returns a bool, True on success. It may also raise: its error is then shown.
    end_fn is always called, with the bool returned by csv_process_fn (False if it raised).
    """

    ui_parent: tk.Toplevel
    ui_lock_fn: Callable[[], None]
    ui_unlock_fn: Callable[[], None]

    overlay_dialog_msg: str
    overlay_dialog_wait_ms: int

    csv_process_fn: Callable[[], bool]

    end_msgbox_title: str
    end_msgbox_msg: str
    end_fn: Callable[[bool], None] | None = None


def csv_process_async(cfg: CsvTaskConfig) -> None:
    """Runs the CSV operation of `cfg` in a thread, showing an overlay meanwhile. Once it's done, end_fn is always
    called, even on error."""
    overlay = MsgOverlay.display(cfg.ui_parent, cfg.overlay_dialog_msg, cfg.overlay_dialog_wait_ms)
    cfg.ui_lock_fn()

    def worker() -> None:
        result: bool = False
        error: Exception | None = None
        try:
            result = cfg.csv_process_fn()
        except Exception as err:
            error = err
        finally:
            # send the result to the main thread, to update the UI and finish
            result_queue.put((result, error))

    def end(result: bool, error: Exception | None) -> None:
        overlay.hide(callback=cfg.ui_unlock_fn)
        if result:
            messagebox.showinfo(title=cfg.end_msgbox_title, message=cfg.end_msgbox_msg, parent=cfg.ui_parent)
        elif error is None:
            messagebox.showerror(title=cfg.end_msgbox_title, message=_("Something went wrong"), parent=cfg.ui_parent)
        else:
            msg = _("Something went wrong:\n{error}").format(error=translated_msg(error))
            messagebox.showerror(title=cfg.end_msgbox_title, message=msg, parent=cfg.ui_parent)

        if cfg.end_fn:
            cfg.end_fn(result)

    result_queue = Queue()
    Thread(target=worker, daemon=True).start()
    tk_call_when_ready(cfg.ui_parent, result_queue, end)
