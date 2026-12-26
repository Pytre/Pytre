import logging
import sys
import tkinter as tk
from collections.abc import Iterator
from dataclasses import dataclass
from queue import Queue
from threading import Thread
from tkinter import Event, filedialog, messagebox, ttk

import Pytre_Client.ui_utils as ui_utils
from Pytre_Client.app_theme import set_menus, set_theme, theme_is_on
from Pytre_Client.MsgOverlay import MsgOverlay
from Pytre_Client.remote_login import prompt_remote_credentials
from Pytre_Client.sso_login import prompt_sso_login
from Pytre_Client.ui_utils_csv import CsvTaskConfig, csv_process_async
from Pytre_Client.ui_utils_thread import tk_call_when_ready
from Pytre_Core import utils
from Pytre_Core.about import APP_NAME
from Pytre_Core.i18n import _, ngettext, translated_msg
from Pytre_Core.remote_address import LOCAL_SIGN_IN_URL, MANAGED_FIELDS, RemoteAddress
from Pytre_Core.remote_http import RemoteAuthError, RemoteError, RemoteLocalSignInError, RemoteSsoRequiredError
from Pytre_Core.remotes import Remote, Remotes, plain_http_allowed
from Pytre_Core.users import AuthType, Users


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    utils.log(msg, level=level, sublogger=sublogger)


@dataclass(frozen=True)
class WidgetGroup:
    caption: str
    w_label: ttk.Label
    w_entry: ttk.Widget
    var: tk.Variable


class RemotesWindow(tk.Toplevel):
    @classmethod
    def show(cls, remotes: Remotes, parent=None) -> bool:
        """Create windows and reports if modifications has been made after it has been closed"""
        dialog = RemotesWindow(remotes, parent=parent)
        dialog.wait_window()
        return dialog.remotes_modified

    def __init__(self, remotes: Remotes, parent=None):
        super().__init__()
        self.parent = parent
        if self.parent:
            self.focus_set()
        else:
            assert isinstance(self.master, tk.Tk)
            self.master.withdraw()

        self.detached_items: set[str] = set()
        self.filter_var: tk.StringVar

        self.remotes: Remotes = remotes
        self.default_sort_col: str = "description"
        self.sort_info: dict[str, str | bool | None] = {"col": None, "reverse": None}
        self.remotes_modified: bool = False

        set_theme(self)
        self._setup_ui()
        self._events_binds()

        self.tree_refresh(notify_end=False)

    # ------------------------------------------------------------------------------------------
    # UI setup
    # ------------------------------------------------------------------------------------------
    def _setup_ui(self):
        self.title(f"{APP_NAME} - {_('Remotes management')}")
        self.geometry("650x400")
        if self.parent:
            ui_utils.ui_center(self, self.parent)
        elif sys.platform == "win32":
            self.geometry("+100+75")
        self.resizable(True, True)

        self.ctrl_frame = ttk.Frame(self, padding=1, borderwidth=2)
        self.tree_frame = ttk.Frame(self, padding=1, borderwidth=2)

        self.ctrl_frame.grid(row=0, column=0, padx=0, pady=0, sticky="we")
        self.tree_frame.grid(row=1, column=0, padx=0, pady=0, sticky="nswe")

        self._setup_ui_menu()
        self._setup_ui_ctrl()
        self._setup_ui_tree()

        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

    def _setup_ui_menu(self):
        self.menubar = tk.Menu(self, tearoff=False)

        self.config(menu=self.menubar)

        self.menu_remotes = tk.Menu(self.menubar, tearoff=False)
        self.menu_remotes.add_command(label=_("Add..."), command=self.remote_add)
        self.menu_remotes.add_command(label=_("Edit..."), command=self.remote_modify)
        self.menu_remotes.add_command(label=_("Delete..."), command=self.remote_delete)
        self.menu_remotes.add_separator()
        self.menu_remotes.add_command(label=_("Import..."), command=self.import_remotes)
        self.menu_remotes.add_command(label=_("Export..."), command=self.export_remotes)
        self.menubar.add_cascade(label=_("Remotes"), menu=self.menu_remotes)

        if theme_is_on():
            menus: list[tk.Menu] = [self.menubar, self.menu_remotes]
            set_menus(menus)

    def _setup_ui_ctrl(self):
        self.btn_add = ttk.Button(self.ctrl_frame, text=_("Add"), command=self.remote_add)
        self.btn_modify = ttk.Button(self.ctrl_frame, text=_("Edit"), command=self.remote_modify)
        self.btn_delete = ttk.Button(self.ctrl_frame, text=_("Delete"), command=self.remote_delete)

        filter_label = ttk.Label(self.ctrl_frame, text=_("Filter:"))
        self.filter_var = tk.StringVar()
        self.filter = ttk.Entry(self.ctrl_frame, textvariable=self.filter_var)

        self.btn_add.grid(row=0, column=0, padx=2, pady=2, sticky="nswe")
        self.btn_modify.grid(row=0, column=1, padx=2, pady=2, sticky="nswe")
        self.btn_delete.grid(row=0, column=2, padx=2, pady=2, sticky="nswe")
        filter_label.grid(row=0, column=3, padx=2, pady=2, sticky="nswe")
        self.filter.grid(row=0, column=4, padx=2, pady=2, sticky="nswe")

        self.ctrl_frame.grid_rowconfigure(0, weight=1)
        self.ctrl_frame.grid_columnconfigure(4, weight=1)

    def _setup_ui_tree(self):
        self.tree_frame.grid_rowconfigure(0, weight=1)
        self.tree_frame.grid_columnconfigure(0, weight=1)

        self.tree = ttk.Treeview(self.tree_frame, show="headings", selectmode="extended")
        self.tree_cols_config()

        xbar = ttk.Scrollbar(self.tree_frame, orient=tk.HORIZONTAL, command=self.tree.xview)
        self.tree.configure(xscrollcommand=xbar.set)
        ybar = ttk.Scrollbar(self.tree_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=ybar.set)

        self.tree.grid(row=0, column=0, columnspan=1, padx=2, pady=2, sticky="nswe")
        xbar.grid(row=1, column=0, sticky="we")
        ybar.grid(row=0, column=1, sticky="ns")

    def _tree_cols(self) -> dict:
        cols = {
            "description": {"text": _("Label"), "minwidth": 125, "stretch": False},
            "url": {"text": _("URL"), "minwidth": 200, "stretch": True},
            "port": {"text": _("Port"), "minwidth": 50, "stretch": False},
            "username": {"text": _("Login"), "minwidth": 100, "stretch": False},
            "managed": {"text": _("Managed"), "minwidth": 50, "stretch": False},
        }

        return cols

    # ------------------------------------------------------------------------------------------
    # Event bindings
    # ------------------------------------------------------------------------------------------
    def _events_binds(self):
        self.filter.bind("<KeyRelease>", lambda _: self.tree_filter())

        self.tree.bind("<Home>", lambda e: self.tree_select_pos(0, e))
        self.tree.bind("<End>", lambda e: self.tree_select_pos(-1, e))
        self.tree.bind("<Next>", lambda e: self.tree_select_move(10, e))
        self.tree.bind("<Prior>", lambda e: self.tree_select_move(-10, e))
        self.tree.bind("<Double-Button-1>", lambda e: self.remote_modify())
        self.tree.bind("<Button-3>", lambda e: self.menu_remotes.tk_popup(e.x_root, e.y_root))

        self.protocol("WM_DELETE_WINDOW", self.app_exit)  # closing the window goes through app_exit()

    # ------------------------------------------------------------------------------------------
    # UI update
    # ------------------------------------------------------------------------------------------
    def tree_cols_config(self):
        cols = self._tree_cols()

        # update the configuration of the columns
        self.tree.configure(columns=list(cols.keys()))

        # configure each column and its heading
        for col, attr in cols.items():
            self.tree.heading(col, text=attr["text"], command=lambda c=col: self.tree_header_click(c))
            self.tree.column(col, width=attr["minwidth"], minwidth=attr["minwidth"], stretch=attr["stretch"])
            if col == "managed":
                self.tree.column(col, anchor=tk.CENTER)

    def tree_filter(self, cols: list[str] | None = None):
        cols = list(cols) if cols else list(self._tree_cols().keys())
        i = 0
        while i < len(cols):
            if cols[i] not in self.tree["columns"]:
                log(f"Error when filtering: '{cols[i]}' doesn't exist in the tree columns", logging.WARNING)
                cols.pop(i)
            else:
                i += 1

        text_filter = self.filter_var.get()
        if text_filter == "" and self.detached_items == {}:
            return

        all_items = set(self.tree.get_children("")) | self.detached_items
        for item in all_items:
            hide = True
            for col in cols:
                value: str = self.tree.set(item, col)
                if text_filter == "" or value.lower().find(text_filter.lower()) != -1:
                    hide = False
                    break

            if hide and item not in self.detached_items:
                self.tree.detach(item)
                self.detached_items.add(item)
            elif not hide and item in self.detached_items:
                self.tree.move(item, "", tk.END)
                self.tree_sort(str(self.sort_info["col"]), bool(self.sort_info["reverse"]))
                self.detached_items.remove(item)

    def tree_sort(self, sort_col: str = "", reverse: bool = False):
        sort_col = self.default_sort_col if sort_col == "" else sort_col

        # sort the column
        items = list(self.tree.get_children(""))
        items.sort(reverse=reverse, key=lambda k: self.tree.set(k, sort_col))
        for i, item in enumerate(items):
            self.tree.move(item, "", i)

        # update the column headings with the sort indicator
        cols = {sort_col, old_col} if (old_col := self.sort_info["col"]) else {sort_col}
        for col in cols:
            title = self._tree_cols()[col]["text"]
            if col == sort_col:
                sort_symbols = ("\U000025b3", "\U000025bd")
                title = f"{title} {sort_symbols[0]}" if not reverse else f"{title} {sort_symbols[1]}"
            self.tree.heading(col, text=title)

        # remember the last sort
        self.sort_info["col"] = sort_col
        self.sort_info["reverse"] = reverse

    def tree_header_click(self, col: str):
        reverse = False
        if col == self.sort_info["col"] and self.sort_info["reverse"] is False:
            reverse = True

        self.tree_sort(col, reverse)

    def tree_refresh(self, sort_col: str = "", notify_end: bool = True):
        sort_col = self.default_sort_col if sort_col == "" else sort_col

        overlay = MsgOverlay.display(self, _("Loading the remotes..."), 1500)
        self.lock_ui()

        def worker():
            remotes: dict[str, Remote] = {}
            try:
                remotes = self.remotes.get_all_remotes()
            finally:
                # send the end message, to update the UI and finish in the main thread
                result_queue.put(remotes)

        def refresh_end(remotes: dict[str, Remote]):
            cols = self._tree_cols()

            self.tree.delete(*self.tree.get_children())
            self.tree.delete(*self.detached_items)
            self.detached_items = set()

            for uuid, remote in remotes.items():
                values: list = []
                for col in cols:
                    try:
                        value = getattr(remote.address, col)
                        if isinstance(value, bool):
                            value = "\u2713" if value is True else ""
                        values.append(value)
                    except AttributeError:
                        log(f"Error trying to retrieve inexistant attributes {col} for remotes object", logging.ERROR)

                try:
                    self.tree.insert("", tk.END, iid=uuid, values=values)
                except Exception as e:
                    messagebox.showerror(_("Error loading the list"), translated_msg(e))

            self.tree_sort(sort_col)
            self.tree_filter()

            overlay.hide(callback=self.unlock_ui)

            if notify_end:
                messagebox.showinfo(_("Reloading"), _("Remotes list reloaded"), parent=self)

        result_queue = Queue()
        Thread(target=worker, daemon=True).start()
        tk_call_when_ready(self, result_queue, refresh_end)

    def tree_select_pos(self, pos: int, e: Event | None = None):
        if e is not None and e.widget is self.filter:  # disabled while typing in the filter
            return

        ui_utils.tree_select_pos(self.tree, pos)

    def tree_select_move(self, offset: int, e: Event | None = None):
        if e is not None and e.widget is self.filter:  # disabled while typing in the filter
            return

        ui_utils.tree_select_move(self.tree, offset)

    def app_exit(self, _: Event | None = None):
        self.destroy()
        if self.parent is None:
            self.quit()

    # ------------------------------------------------------------------------------------------
    # Lock / Unlock UI
    # ------------------------------------------------------------------------------------------
    def menu_commands(self, menu: tk.Menu) -> Iterator[tuple[tk.Menu, int]]:
        end_index = menu.index("end")
        if end_index is None:
            return

        for i in range(end_index + 1):
            try:
                entry_type = menu.type(i)
            except tk.TclError:
                continue

            if entry_type == "command":
                yield (menu, i)
            elif entry_type == "cascade":
                submenu_name = menu.entrycget(i, "menu")
                if submenu_name:
                    submenu = menu.nametowidget(submenu_name)
                    yield from self.menu_commands(submenu)

    def lock_ui(self):
        # disable all menus
        menu: tk.Menu
        for menu, index in self.menu_commands(self.menubar):
            menu.entryconfig(index, state="disable")

        # disable all widgets
        frames_lst = self.ctrl_frame.winfo_children() + self.tree_frame.winfo_children()
        for widget in frames_lst:
            if type(widget) in [ttk.Button, ttk.Entry]:
                widget["state"] = "disable"
            elif widget == self.tree:
                self.tree["selectmode"] = "none"

    def unlock_ui(self):
        # enable all menus
        menu: tk.Menu
        for menu, index in self.menu_commands(self.menubar):
            menu.entryconfig(index, state="normal")

        # enable all widgets
        frames_lst = self.ctrl_frame.winfo_children() + self.tree_frame.winfo_children()
        for widget in frames_lst:
            if type(widget) in [ttk.Button, ttk.Entry]:
                widget["state"] = "enable"
            elif widget == self.tree:
                self.tree["selectmode"] = "extended"

    # ------------------------------------------------------------------------------------------
    # Other methods
    # ------------------------------------------------------------------------------------------
    def remote_add(self):
        RemoteDialog(self)

    def remote_modify(self):
        items = self.tree.selection()
        if items:
            remote: Remote | None = self.remotes.find_remote_from_uuid(items[0])
            if remote:
                RemoteDialog(self, remote)

    def remote_delete(self):
        items = self.tree.selection()

        if not self._delete_confirm(items):
            return

        nb_ok, errors = 0, []
        for item in items:
            remote: Remote | None = self.remotes.find_remote_from_uuid(item)
            try:
                if remote:
                    remote.delete()
                    self.remotes_modified = True
                self.tree.delete(item)
                nb_ok += 1
            except (LookupError, ValueError) as e:
                description = remote.address.description_for_ui if remote else item
                errors.append(_("{description}: {error}").format(description=description, error=translated_msg(e)))

        self._delete_after_msg(nb_ok, errors)

    def _delete_confirm(self, items: tuple[str, ...]) -> bool:
        if len(items) == 0:
            return False
        elif len(items) == 1:
            item_vals = self.tree.item(items[0], "values")
            url = item_vals[list(self._tree_cols()).index("url")]
            port = item_vals[list(self._tree_cols()).index("port")]
            username = item_vals[list(self._tree_cols()).index("username")]
            msg = _("Confirm the deletion of:\n{url};{port}\nwith login: {username}").format(
                url=url, port=port, username=username
            )
        else:
            msg = ngettext(
                "Confirm the deletion of {count} remote", "Confirm the deletion of {count} remotes", len(items)
            ).format(count=len(items))

        return messagebox.askokcancel(title=_("Deletion"), message=msg, parent=self, icon=messagebox.WARNING)

    def _delete_after_msg(self, nb_ok: int, errors: list[str]):
        details = f"\n{errors[0]}" if len(errors) == 1 else "".join(f"\n- {error}" for error in errors)

        if nb_ok == 0:
            msg = _("No remote could be deleted:") + details if errors else _("No remote could be deleted")
        else:
            msg = ngettext("{count} remote has been deleted", "{count} remotes have been deleted", nb_ok).format(
                count=nb_ok
            )
            if errors:
                msg = ngettext(
                    "{deleted} and {count} couldn't be:", "{deleted} and {count} couldn't be:", len(errors)
                ).format(deleted=msg, count=len(errors))
                msg += details

        messagebox.showinfo(title=_("Deletion"), message=msg, parent=self)

    def import_remotes(self):
        title = _("File to import")
        types = ((_("CSV file"), "*.csv"), (_("All files"), "*.*"))
        filename = filedialog.askopenfilename(title=title, filetypes=types, parent=self)
        if not filename:
            return

        def import_end(result: bool) -> None:
            if result:
                self.remotes_modified = True
            self.tree_refresh()

        csv_task_cfg = CsvTaskConfig(
            ui_parent=self,
            ui_lock_fn=self.lock_ui,
            ui_unlock_fn=self.unlock_ui,
            overlay_dialog_msg=_("Importing the remotes..."),
            overlay_dialog_wait_ms=1500,
            csv_process_fn=lambda: self.remotes.csv_import(filename),
            end_msgbox_title=_("Import"),
            end_msgbox_msg=_("Import of the remotes ended"),
            end_fn=import_end,
        )

        csv_process_async(csv_task_cfg)

    def export_remotes(self):
        title = _("File to export")

        msg = _("Do you want the passwords to be encrypted?")
        encrypt_pwd = messagebox.askyesno(title=title, message=msg, parent=self)

        types = ((_("CSV file"), "*.csv"),)
        filename = filedialog.asksaveasfilename(title=title, filetypes=types, defaultextension=".csv", parent=self)
        if not filename:
            return

        csv_task_cfg = CsvTaskConfig(
            ui_parent=self,
            ui_lock_fn=self.lock_ui,
            ui_unlock_fn=self.unlock_ui,
            overlay_dialog_msg=_("Exporting the remotes..."),
            overlay_dialog_wait_ms=1500,
            csv_process_fn=lambda: self.remotes.csv_export(filename, overwrite=True, encrypt=encrypt_pwd),
            end_msgbox_title=_("Export"),
            end_msgbox_msg=_("Export of the remotes ended"),
            end_fn=None,
        )

        csv_process_async(csv_task_cfg)


class RemoteDialog(tk.Toplevel):
    def __init__(self, parent: RemotesWindow, remote: Remote | None = None):
        super().__init__(master=parent)
        self.parent: RemotesWindow = parent

        self.remotes: Remotes = self.parent.remotes
        self.remote: Remote | None = remote
        self.remote_modified: bool = False

        self.focus_set()
        if sys.platform == "linux":
            self.update_idletasks()  # needed to update correctly on Linux
        ui_utils.ui_disable_parent(self, self.parent)
        self.transient(self.parent)

        set_theme(self)
        self._setup_ui()
        self._events_binds()

        if self.remote:
            self.set_entries()
            if self.remote.managed:
                self._setup_managed_fields_state()

    # ------------------------------------------------------------------------------------------
    # UI setup
    # ------------------------------------------------------------------------------------------
    def _setup_ui(self):
        if not self.remote:
            self.title(f"{APP_NAME} - {_('Add a remote')}")
        elif self.remote.managed:
            self.title(f"{APP_NAME} - {_('Edit a remote (deployed by your administrator)')}")
        else:
            self.title(f"{APP_NAME} - {_('Edit a remote')}")

        self.minsize(width=400, height=100)
        self.geometry(f"+{self.parent.winfo_x() + 200}+{self.parent.winfo_y() + 150}")
        self.resizable(True, True)

        self.entries_frame = ttk.Frame(self, padding=1, borderwidth=2)
        self.groups_frame = ttk.Frame(self, padding=2, borderwidth=2)
        self.buttons_frame = ttk.Frame(self, padding=1, borderwidth=2)

        self.entries_frame.grid(row=0, column=0, padx=4, pady=4, sticky="nswe")
        self.groups_frame.grid(row=1, column=0, padx=4, pady=4, sticky="nswe")
        self.buttons_frame.grid(row=2, column=0, padx=4, pady=4, sticky="nswe")

        self.rowconfigure(1, weight=1)
        self.columnconfigure(0, weight=1)

        self._setup_entries()
        self._setup_buttons()

    def _setup_entries(self):
        self.entries_frame.columnconfigure(1, weight=1)

        entries_caption: dict[str, str] = {
            "description": _("Label"),
            "url": _("URL"),
            "port": _("Port"),
            "auth_method": _("Auth type"),
            "username": _("Login"),
            "password": _("Password"),
            "allow_unsecure_channel": _("Allow over an unsecure channel"),
            "ask_for_login": _("Ask to log in at startup"),
        }
        self.entries: dict[str, WidgetGroup] = {}

        num_row = 0
        for key, caption in entries_caption.items():
            my_label = ttk.Label(self.entries_frame, text=_("{description}:").format(description=caption) + " ")

            label_col, entry_col = 0, 1
            label_span, entry_span = 1, 3

            if key == "password":
                entry_span = 1
                my_tk_var = tk.StringVar()
                my_entry = ttk.Entry(self.entries_frame, textvariable=my_tk_var)
                reveal_button = ttk.Button(self.entries_frame, width=8)
                reveal_button.config(command=lambda wc=reveal_button, wt=my_entry: self.toggle_password(wc, wt))
                self.toggle_password(reveal_button, my_entry)
                reveal_button.grid(row=num_row, column=2, columnspan=2, padx=2, pady=2, sticky="nswe")
            elif key == "port":
                my_tk_var = tk.IntVar()
                my_entry = ttk.Entry(self.entries_frame, textvariable=my_tk_var)
            elif key in ("allow_unsecure_channel", "ask_for_login"):
                label_col, entry_col = 0, 2
                label_span, entry_span = 2, 1
                default_value = key == "ask_for_login"
                my_tk_var = tk.BooleanVar(value=default_value)
                my_entry = ttk.Checkbutton(self.entries_frame, variable=my_tk_var, onvalue=True, offvalue=False)
            elif key == "auth_method":
                my_tk_var = tk.StringVar(value=str(AuthType.BASIC))
                my_tk_var.trace_add("write", self._update_auth_method_fields_state)
                my_entry = ttk.Combobox(self.entries_frame, textvariable=my_tk_var, state="readonly")
                my_entry.configure(values=(str(AuthType.BASIC), str(AuthType.LOCAL), str(AuthType.OIDC)))
            else:
                my_tk_var = tk.StringVar()
                my_entry = ttk.Entry(self.entries_frame, textvariable=my_tk_var)

            self.entries[key] = WidgetGroup(caption=caption, w_label=my_label, w_entry=my_entry, var=my_tk_var)

            if key == "allow_unsecure_channel" and not plain_http_allowed():
                # hidden but kept, so its value is saved unchanged: the policy ignores it, plain HTTP to another
                # machine is not allowed
                continue

            my_label.grid(row=num_row, column=label_col, columnspan=label_span, padx=2, pady=2, ipady=4, sticky="nswe")
            my_entry.grid(row=num_row, column=entry_col, columnspan=entry_span, padx=2, pady=2, sticky="nswe")
            num_row += 1

        self._update_auth_method_fields_state()

    def _setup_buttons(self):
        self.buttons_frame.columnconfigure(0, weight=1)

        self.btn_save = ttk.Button(self.buttons_frame, text=_("Save"), command=self.remote_save)
        self.btn_cancel = ttk.Button(self.buttons_frame, text=_("Cancel"), command=self.close)

        self.btn_save.grid(row=0, column=1, padx=2, pady=2, sticky="nse")
        self.btn_cancel.grid(row=0, column=2, padx=2, pady=2, sticky="nse")

    def _setup_managed_fields_state(self) -> None:
        """The fields of a remote deployed by the administrator are kept in sync with its file"""
        for key in MANAGED_FIELDS:
            widget = self.entries[key].w_entry
            if isinstance(widget, (ttk.Entry, ttk.Checkbutton)):
                widget.configure(state="disabled")

    # ------------------------------------------------------------------------------------------
    # Event bindings
    # ------------------------------------------------------------------------------------------
    def _events_binds(self):
        self.protocol("WM_DELETE_WINDOW", self.close)  # closing the window goes through close()

    def _update_auth_method_fields_state(self, *_args) -> None:
        """Disable username/password when auth_method isn't basic. A Local remote signs in to the server of this
        machine as the account of this session: its URL and username are filled in, plain HTTP needs no permission,
        only its port is left."""
        auth_method = AuthType.from_value(self.entries["auth_method"].var.get())
        is_local = auth_method is AuthType.LOCAL
        is_deployed = self.remote is not None and self.remote.managed

        # username and password are only enabled for a basic authentication
        state = "normal" if auth_method is AuthType.BASIC else "disabled"
        for entry_name in ("username", "password"):
            entry = self.entries[entry_name].w_entry
            assert isinstance(entry, ttk.Entry)
            entry.configure(state=state)

        # a local remote signs in to this machine, as the account of this session, over plain HTTP to itself
        if is_local:
            self.entries["url"].var.set(LOCAL_SIGN_IN_URL)
            self.entries["username"].var.set(Users.get_current_username())
            self.entries["allow_unsecure_channel"].var.set(False)

        # disable url and plain HTTP if local or deployed, otherwise enable them (they may have been disabled)
        state = "disabled" if is_local or is_deployed else "normal"
        for entry_name in ("url", "allow_unsecure_channel"):
            entry = self.entries[entry_name].w_entry
            assert isinstance(entry, (ttk.Entry, ttk.Checkbutton))
            entry.configure(state=state)

    # ------------------------------------------------------------------------------------------
    # Other methods
    # ------------------------------------------------------------------------------------------
    def set_entries(self):
        if self.remote is None:
            raise RuntimeError("No remote selected!")

        for key, w_group in self.entries.items():
            val = getattr(self.remote.address, key, "")
            if key == "auth_method":
                val = str(val)
            w_group.var.set(val)

    def toggle_password(self, w_caller: ttk.Button, w_target: ttk.Entry, hide_char: str = "\U000025cf"):
        ui_utils.toggle_password(w_caller, w_target, hide_char)

    def remote_save(self):
        if self.remote:
            remote = self.remote
        else:
            remote: Remote = Remote(self.remotes, RemoteAddress("", 8000, ""))

        self._save_and_test(remote)

    def _save_and_test(self, remote: Remote, retry: bool = False):
        """Save `remote` and check access via `login()`. On invalid credentials, offers to correct them and retries.
        On `retry` the credentials prompt applies corrected values directly to `remote.address` and a `login()` is
        always attempted since credentials were just re-entered."""

        overlay = MsgOverlay.display(self, _("Saving..."), 0)
        address = remote.address
        original_address = (address.url, address.port, address.auth_method, address.username, address.password)

        # update the infos of the remote
        if not retry:
            for key, w_group in self.entries.items():
                val = w_group.var.get()
                if key == "auth_method":
                    val = AuthType.from_value(val) or AuthType.BASIC
                setattr(remote.address, key, val)

        # save the infos
        def worker():
            msg: str = ""
            invalid_credentials: bool = False
            sso_required: bool = False
            try:
                remote.save()
                address = remote.address
                modified_address = (address.url, address.port, address.auth_method, address.username, address.password)
                if retry or modified_address != original_address:
                    address.refresh_token, address.access_token = "", ""
                    remote.login()
            except RemoteSsoRequiredError:
                sso_required = True
            except RemoteAuthError:
                invalid_credentials = True
            except RemoteLocalSignInError as e:
                msg = _("Remote saved, but the server refused the sign-in:\n{error}").format(error=translated_msg(e))
            except RemoteError:
                pass  # ignore other login error
            except Exception as e:
                msg = _("Unexpected error while saving:\n{error}").format(error=translated_msg(e))

            result_queue.put((msg, invalid_credentials, sso_required))

        def save_end(error_msg: str = "", invalid_credentials: bool = False, sso_required: bool = False):
            overlay.hide()

            if sso_required:
                prompt_sso_login(self, remote, on_done=lambda _: self._abandon_and_close())
            elif invalid_credentials:
                prompt = _("Invalid login or password.\nCorrect them to be able to log in:")
                if prompt_remote_credentials(remote, parent=self, prompt=prompt, save=False):
                    self._save_and_test(remote, retry=True)  # retry with new credentials
                else:
                    self._abandon_and_close()
            elif error_msg:
                messagebox.showerror(title=_("Saving error"), message=error_msg, parent=self)
            else:
                self._abandon_and_close()

        result_queue = Queue()
        Thread(target=worker, daemon=True).start()
        tk_call_when_ready(self, result_queue, save_end)

    def _abandon_and_close(self):
        self.remote_modified = True
        self.close()

    def close(self, _: Event | None = None):
        ui_utils.ui_undisable_parent(self, self.parent)

        if self.remote_modified:
            self.parent.remotes_modified = True
            self.parent.tree_refresh(notify_end=False)
        self.parent.focus_set()

        self.destroy()


if __name__ == "__main__":
    remotes = Remotes()
    my_app = RemotesWindow(remotes)
    my_app.mainloop()
