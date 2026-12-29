import json
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import Event, messagebox, ttk
from typing import Any, cast

import Pytre_Client.ui_utils as ui_utils
from Pytre_Client.app_theme import set_menus, set_theme, theme_is_on
from Pytre_Client.save_as import save_as
from Pytre_Core import logs_user, utils
from Pytre_Core.about import APP_NAME
from Pytre_Core.formats import TIME_FORMAT
from Pytre_Core.i18n import _
from Pytre_Core.user_prefs import UserPrefs


class LogsWindow(tk.Toplevel):
    def __init__(self, user_logs: logs_user.UserLogs, user_prefs: UserPrefs, parent=None, query_name=""):
        super().__init__()
        self.parent = parent
        if self.parent:
            self.focus_set()
        else:
            assert isinstance(self.master, tk.Tk)
            self.master.withdraw()

        self.user_logs: logs_user.UserLogs = user_logs
        self.user_prefs: UserPrefs = user_prefs

        self.query_name: str = query_name
        self.saved_query_name: str = ""  # to filter on the query again after showing every query
        self.stats_mode: bool = False
        self.sort_info: dict[str, str | bool | None] = {"col": None, "reverse": None}
        self._sort_values: dict[str, dict[str, Any]] = {}  # iid -> column -> value before formatting

        set_theme(self)
        self._setup_ui()
        self._events_binds()

        self.tree_refresh()
        self.tree_select_pos(0)
        self.tree.focus_set()

    # ------------------------------------------------------------------------------------------
    # UI setup
    # ------------------------------------------------------------------------------------------
    def _setup_ui(self):
        self.title(f"{APP_NAME} - {_('Extractions')}")
        if self.parent:
            self.geometry(f"640x750+{self.parent.winfo_x() + 130}+{self.parent.winfo_y() - 20}")
        else:
            self.geometry("640x750")
            ui_utils.ui_center(self)

        self.resizable(True, True)

        self.top_frame = ttk.PanedWindow(self, orient=tk.VERTICAL)
        self.ctrl_frame = ttk.Frame(self, padding=1, borderwidth=2)

        self.top_frame.grid(row=0, column=0, padx=0, pady=0, sticky="nswe")
        self.ctrl_frame.grid(row=1, column=0, padx=0, pady=0, sticky="we")

        self._setup_ui_menu()
        self._setup_ui_top()
        self._setup_ui_ctrl()

        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)

    def _setup_ui_menu(self):
        self.menubar = tk.Menu(self, tearoff=False)

        self.config(menu=self.menubar)

        self.menu_extract = tk.Menu(self.menubar, tearoff=False)
        self.menu_extract.add_command(label=_("Open..."), command=self.open_file)
        self.menu_extract.add_command(label=_("Save as..."), command=self.save_as)
        self.menu_extract.add_command(label=_("Folder..."), command=self.open_folder)
        self.menu_extract.add_command(label=_("Reload"), command=self.tree_refresh)
        self.menu_extract.add_separator()
        self.menu_extract.add_command(label=_("Show all"), command=self.show_all_queries)
        self.menu_show_all_idx = ui_utils.menu_last_entry_idx(self.menu_extract)
        self.menu_extract.add_command(label=_("Stats view"), command=self.show_all_stats)
        self.menu_stats_idx = ui_utils.menu_last_entry_idx(self.menu_extract)
        self.menu_extract.add_separator()
        self.menu_extract.add_command(label=_("Close"), command=self.app_exit)
        self.menubar.add_cascade(label=_("Extractions"), menu=self.menu_extract)

        if theme_is_on():
            menus: list[tk.Menu] = [self.menubar, self.menu_extract]
            set_menus(menus)

    def _setup_ui_ctrl(self):
        self.btn_stats = ttk.Button(self.ctrl_frame, text=_("Stats"), command=self.show_query_stats)
        self.btn_open = ttk.Button(self.ctrl_frame, text=_("Open"), command=self.open_file)
        self.btn_save_as = ttk.Button(self.ctrl_frame, text=_("Save as"), command=self.save_as)
        self.btn_folder = ttk.Button(self.ctrl_frame, text=_("Folder"), command=self.open_folder)

        self.btn_stats.grid(row=0, column=0, padx=2, pady=2, sticky="nswe")
        self.btn_open.grid(row=0, column=2, padx=2, pady=2, sticky="nswe")
        self.btn_save_as.grid(row=0, column=3, padx=2, pady=2, sticky="nswe")
        self.btn_folder.grid(row=0, column=4, padx=2, pady=2, sticky="nswe")

        self.ctrl_frame.grid_rowconfigure(0, weight=1)
        self.ctrl_frame.grid_columnconfigure(1, weight=1)

    def _setup_ui_top(self):
        self.tree_frame = ttk.Frame(self.top_frame, padding=1, borderwidth=2)
        self.params_frame = ttk.Frame(self.top_frame, padding=1, borderwidth=2)

        self._setup_ui_tree()
        self._setup_ui_params()

        self.top_frame.add(self.tree_frame, weight=2)
        self.top_frame.add(self.params_frame, weight=1)

        self.top_frame.grid_rowconfigure(0, weight=1)
        self.top_frame.grid_columnconfigure(0, weight=1)

    def _tree_cols_grp(self) -> dict:
        common = {
            "num": {"attr": "", "text": _("Num"), "width": 45, "anchor": "e", "stretch": False},
            "server": {"attr": "server", "text": _("Server"), "width": 100, "stretch": False},
            "query": {"attr": "query", "text": _("Query"), "width": 125, "stretch": False},
        }
        queries = {
            "date": {"attr": "start", "text": _("Date"), "width": 140, "anchor": "e", "stretch": False},
            "duration": {"attr": "duration", "text": _("Duration"), "width": 75, "anchor": "e", "stretch": False},
            "nb_rows": {"attr": "nb_rows", "text": _("Rows"), "width": 75, "anchor": "e", "stretch": False},
            "file": {"attr": "file", "text": "", "width": 40, "stretch": True},
        }
        queries_hidden = {
            "fullpath": {"attr": "file", "text": "", "width": 40, "stretch": False},
            "parameters": {"attr": "parameters", "text": "", "width": 40, "stretch": False},
        }
        stats = {
            "nb_run": {"attr": "nb_run", "text": _("Runs"), "width": 45, "anchor": "e", "stretch": False},
            "min_run": {"attr": "min_run", "text": _("Min"), "width": 75, "anchor": "e", "stretch": False},
            "max_run": {"attr": "max_run", "text": _("Max"), "width": 75, "anchor": "e", "stretch": False},
            "last_date": {"attr": "last_run", "text": _("Date"), "width": 140, "anchor": "e", "stretch": True},
        }

        cols_grp = {
            "common": common,
            "queries": queries,
            "queries_hidden": queries_hidden,
            "stats": stats,
        }

        return cols_grp

    def _tree_cols_all(self) -> dict:
        cols_grp: dict[str, dict] = self._tree_cols_grp()
        cols: dict = {}
        for c in cols_grp.values():
            cols.update(c)

        return cols

    def _setup_ui_tree(self):
        cols: dict = self._tree_cols_all()

        self.tree = ttk.Treeview(
            self.tree_frame, height=20, columns=list(cols.keys()), show="headings", selectmode="browse"
        )
        for col, attr in cols.items():
            self.tree.heading(col, text=attr["text"], command=lambda c=col: self.tree_header_click(c))
            self.tree.column(col, width=attr["width"], stretch=attr["stretch"])
            if val := attr.get("anchor", ""):
                self.tree.column(col, anchor=val)

        xbar = ttk.Scrollbar(self.tree_frame, orient=tk.HORIZONTAL, command=self.tree.xview)
        self.tree.configure(xscrollcommand=xbar.set)
        ybar = ttk.Scrollbar(self.tree_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=ybar.set)

        self.tree.grid(row=0, column=0, columnspan=1, padx=2, pady=2, sticky="nswe")
        xbar.grid(row=1, column=0, sticky="we")
        ybar.grid(row=0, column=1, sticky="ns")

        self.tree_frame.grid_rowconfigure(0, weight=1)
        self.tree_frame.grid_columnconfigure(0, weight=1)

    def _setup_ui_params(self):
        self.textbox = tk.Text(self.params_frame, height=14, width=400, wrap="none", state=tk.DISABLED)
        x_scrollbar = ttk.Scrollbar(self.params_frame, orient="horizontal", command=self.textbox.xview)
        y_scrollbar = ttk.Scrollbar(self.params_frame, orient="vertical", command=self.textbox.yview)

        self.textbox["xscrollcommand"] = x_scrollbar.set
        self.textbox["yscrollcommand"] = y_scrollbar.set

        self.textbox.grid(row=0, column=0, sticky="nswe")
        x_scrollbar.grid(row=1, column=0, sticky="we")
        y_scrollbar.grid(row=0, column=1, sticky="ns")

        self.params_frame.grid_columnconfigure(0, weight=1)
        self.params_frame.grid_rowconfigure(0, weight=1)

    # ------------------------------------------------------------------------------------------
    # Event bindings
    # ------------------------------------------------------------------------------------------
    def _events_binds(self):
        self.tree.bind("<<TreeviewSelect>>", lambda _: self.show_query_params())
        self.tree.bind("<Double-Button-1>", lambda _: self.open_file())
        self.tree.bind("<Return>", lambda _: self.open_file())
        self.tree.bind("<Home>", lambda _: self.tree_select_pos(0))
        self.tree.bind("<End>", lambda _: self.tree_select_pos(-1))
        self.tree.bind("<Next>", lambda _: self.tree_select_move(10))
        self.tree.bind("<Prior>", lambda _: self.tree_select_move(-10))

        self.bind("<Escape>", self.app_exit)

        self.protocol("WM_DELETE_WINDOW", self.app_exit)  # closing the window goes through app_exit()

    # ------------------------------------------------------------------------------------------
    # UI update
    # ------------------------------------------------------------------------------------------
    def set_cols_to_display(self):
        cols_grp: dict[str, dict] = self._tree_cols_grp()

        display_cols: list[str] = list(cols_grp["common"].keys())
        cols_to_add = list(cols_grp["stats"].keys()) if self.stats_mode else list(cols_grp["queries"].keys())

        display_cols.extend(cols_to_add)
        self.tree["displaycolumns"] = display_cols

    def get_cols_to_update(self) -> dict:
        cols_grp: dict[str, dict] = self._tree_cols_grp()
        cols: dict = cols_grp["common"]
        if self.stats_mode:
            cols.update(cols_grp["stats"])
        else:
            cols.update(cols_grp["queries"])
            cols.update(cols_grp["queries_hidden"])

        return cols

    def tree_refresh(self):
        self.tree.delete(*self.tree.get_children())
        self._sort_values = {}
        self.set_cols_to_display()

        cols_to_update: dict = self.get_cols_to_update()
        rows_to_insert = (
            self.user_logs.get_stats() if self.stats_mode else self.user_logs.get_last_records(self.query_name)
        )

        for count, rows in enumerate(rows_to_insert, start=1):
            if self.stats_mode:
                iid = count
            else:
                assert isinstance(rows, logs_user.LogRecord)
                iid = rows.id
            self.tree.insert("", tk.END, iid=iid)
            sort_values = self._sort_values.setdefault(str(iid), {})

            for col, val in cols_to_update.items():
                value = count if col == "num" else getattr(rows, val["attr"], "")
                sort_values[col] = value  # numbers, dates and durations sort as such, not as their text

                # format the values
                if col in ("date", "last_date"):
                    value = self.datetime_format(value) if isinstance(value, datetime) else ""
                elif col in ("duration", "min_run", "max_run"):
                    value = self.duration_format(value) if isinstance(value, float | int) else ""
                elif col == "file":
                    nb_rows = getattr(rows, "nb_rows", "")
                    file_exists = isinstance(value, (Path, str)) and Path(value).exists()
                    value = "" if nb_rows == 0 or file_exists else "\U0000274c"
                    sort_values[col] = value  # sorts on whether the file is missing, as shown
                elif col in ("num", "nb_rows", "nb_run"):
                    value = self.user_prefs.display_format.number_to_str(cast(int, value))

                value = value or ""
                self.tree.set(iid, column=col, value=value)

        self.show_query_stats()

    def tree_select_move(self, offset: int):
        ui_utils.tree_select_move(self.tree, offset)

    def tree_select_pos(self, pos: int):
        ui_utils.tree_select_pos(self.tree, pos)

    def tree_header_click(self, col: str):
        reverse = False
        if col == self.sort_info["col"] and self.sort_info["reverse"] is False:
            reverse = True

        self.tree_sort(col, reverse)

    def tree_sort(self, sort_col: str = "query", reverse: bool = False):
        # value of the column to sort on, before formatting
        def sort_key(iid: str) -> tuple[bool, Any]:
            value = self._sort_values.get(iid, {}).get(sort_col)
            return value is None, value  # items with a value before those without

        # sort the column
        items = list(self.tree.get_children(""))
        items.sort(reverse=reverse, key=sort_key)
        for i, item in enumerate(items):
            self.tree.move(item, "", i)

        # remember the last sort
        self.sort_info["col"] = sort_col
        self.sort_info["reverse"] = reverse

    def show_query_stats(self):
        stats_lst: list
        stats_txt: str = ""
        date_format = self.user_prefs.display_format.date_format

        item = self.tree.selection()
        query = self.tree.item(item[0])["values"][self.col_idx("query")] if item else self.query_name

        stats_lst = self.user_logs.get_stats(query)
        if stats_lst and len(stats_lst) == 1:
            stats: logs_user.LogStats = stats_lst[0]
            nb_run = self.user_prefs.display_format.number_to_str(stats.nb_run)
            stats_lines = [
                _("Number of runs: {count}").format(count=nb_run),
                _("Minimum duration: {duration}").format(duration=self.duration_format(stats.min_run)),
                _("Maximum duration: {duration}").format(duration=self.duration_format(stats.max_run)),
            ]
            if isinstance(stats.last_run, datetime):
                last_run = _("Last run: {date} at {time}").format(
                    date=datetime.strftime(stats.last_run, date_format),
                    time=datetime.strftime(stats.last_run, TIME_FORMAT),
                )
                stats_lines.append(last_run)
            stats_txt = "\n".join(stats_lines)

        self.textbox["state"] = "normal"
        self.textbox.replace("1.0", "end", stats_txt)
        self.textbox["state"] = "disabled"

    def show_query_params(self):
        item = self.tree.selection()
        params_raw: dict = {}
        json_txt: str = ""
        len_max: int = 0

        if self.stats_mode:
            self.show_query_stats()
            return

        if item:
            json_txt = self.tree.item(item[0])["values"][self.col_idx("parameters")]

        if json_txt:
            params_raw: dict = json.loads(json_txt)
            len_max = len(max([d["description"] for d in params_raw.values()], key=len))

        params_lst = []
        for v in params_raw.values():
            description: str = v["description"]
            p = _("{description}: {value}").format(description=description.ljust(len_max), value=v["val_display"])
            params_lst.append(p)

        params_txt = "\n".join(params_lst)

        self.textbox["state"] = "normal"
        self.textbox.replace("1.0", "end", params_txt)
        self.textbox["state"] = "disabled"

    def show_all_queries(self):
        if self.stats_mode:
            return
        if not self.query_name and not self.saved_query_name:
            return

        if self.saved_query_name:
            self.query_name = self.saved_query_name
            self.saved_query_name = ""
            self.menu_extract.entryconfig(self.menu_show_all_idx, label=_("Show all"))
        else:
            self.saved_query_name = self.query_name
            self.query_name = ""
            back_label = _("Back to {query}").format(query=self.saved_query_name)
            self.menu_extract.entryconfig(self.menu_show_all_idx, label=back_label)

        self.tree_refresh()

    def show_all_stats(self):
        if self.stats_mode:
            self.stats_mode = False
            self.menu_extract.entryconfig(self.menu_stats_idx, label=_("Stats view"))
        else:
            self.stats_mode = True
            self.menu_extract.entryconfig(self.menu_stats_idx, label=_("Queries view"))

        self.tree_refresh()

    def app_exit(self, _: Event | None = None):
        self.destroy()
        if self.parent is None:
            self.quit()

    # ------------------------------------------------------------------------------------------
    # Other methods
    # ------------------------------------------------------------------------------------------
    def datetime_format(self, value: datetime) -> str:
        """`value` as the date in the format of the language, then the time: 31/01/2026 at 14:05:12"""
        date_txt = datetime.strftime(value, self.user_prefs.display_format.date_format)
        return _("{date} at {time}").format(date=date_txt, time=datetime.strftime(value, TIME_FORMAT))

    def duration_format(self, secs: float) -> str:
        min = int(secs // 60)
        sec = round(secs % 60)
        text = f"{min} min {str(sec).rjust(2, '0')}"
        return text

    def open_file(self) -> None:
        """Opens the selected extraction with its application"""
        if file := self._selected_file():
            utils.startfile(file)

    def open_folder(self) -> None:
        """Shows the selected extraction in its folder, in the file manager"""
        if file := self._selected_file():
            utils.showfile(file)

    def save_as(self):
        src: Path | None = self._selected_file(ignore_missing=True)
        if src:
            save_as(self.user_prefs, self, src)

    def _selected_file(self, ignore_missing: bool = False) -> Path | None:
        """The selected extraction, None if nothing is selected. None too if it no longer exists, the user being told,
        unless `ignore_missing` is True."""
        item = self.tree.selection()
        file: Path | None = None
        if item:
            file = Path(self.tree.item(item[0])["values"][self.col_idx("fullpath")])

        if file and not file.exists() and not ignore_missing:
            messagebox.showerror(_("Error"), _("The file doesn't exist"), parent=self)
            file = None

        return file

    def col_idx(self, col_id: str):
        return list(self._tree_cols_all()).index(col_id)


if __name__ == "__main__":
    user_logs = logs_user.UserLogs()
    user_prefs = UserPrefs()
    my_app = LogsWindow(user_logs, user_prefs)
    my_app.mainloop()
