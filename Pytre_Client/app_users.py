import logging
import sys
import tkinter as tk
from collections.abc import Iterator
from dataclasses import dataclass
from queue import Queue
from threading import Thread
from tkinter import Event, filedialog, font, messagebox, ttk

import Pytre_Client.ui_utils as ui_utils
from Pytre_Client.app_theme import ThemeColors, set_menus, set_theme, theme_is_on
from Pytre_Client.InputDialog import InputDialog
from Pytre_Client.MsgOverlay import MsgOverlay
from Pytre_Client.ui_utils_csv import CsvTaskConfig, csv_process_async
from Pytre_Client.ui_utils_thread import tk_call_when_ready
from Pytre_Core import utils
from Pytre_Core.about import APP_NAME
from Pytre_Core.i18n import _, ngettext, translated_msg
from Pytre_Core.kee import Kee
from Pytre_Core.system_errors import file_error
from Pytre_Core.users import AuthType, User, UserField, Users

CUSTOM_ATTR_PREFIX = "attrib__"  # key of a custom attribute in the columns and the form, apart from the User's fields


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    utils.log(msg, level=level, sublogger=sublogger)


def custom_attr_name(key: str) -> str | None:
    """Name of the custom attribute of the column or form entry `key`, None for a field of User"""
    return key.removeprefix(CUSTOM_ATTR_PREFIX) if key.startswith(CUSTOM_ATTR_PREFIX) else None


class UsersWindow(tk.Toplevel):
    def __init__(self, users: Users, pwd_infos: bool = False, parent=None):
        super().__init__()
        self.parent = parent
        if self.parent:
            self.focus_set()
        else:
            assert isinstance(self.master, tk.Tk)
            self.master.withdraw()

        self.detached_items: set[str] = set()
        self.filter_var: tk.StringVar

        self.users: Users = users
        self.pwd_infos: bool = pwd_infos
        self.default_sort_col: str = "display_name"
        self.sort_info: dict[str, str | bool | None] = {"col": None, "reverse": None}
        self.groups: set = set()

        set_theme(self)
        self._setup_ui()
        self._events_binds()

        self.tree_refresh(notify_end=False)

    # ------------------------------------------------------------------------------------------
    # UI setup
    # ------------------------------------------------------------------------------------------
    def _setup_ui(self):
        self.title(f"{APP_NAME} - {_('Users management')}")
        self.geometry("1000x800")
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

        menu_users = tk.Menu(self.menubar, tearoff=False)
        menu_users.add_command(label=_("Add..."), command=self.user_add)
        menu_users.add_command(label=_("Edit..."), command=self.user_modify)
        menu_users.add_command(label=_("Delete..."), command=self.user_delete)
        menu_users.add_separator()
        menu_users.add_command(label=_("Import..."), command=self.import_users)
        menu_users.add_command(label=_("Export..."), command=self.export_users)
        menu_users.add_separator()
        menu_users.add_command(label=_("Reload"), command=self.tree_refresh)
        self.menubar.add_cascade(label=_("Users"), menu=menu_users)

        menu_groups = tk.Menu(self.menubar, tearoff=False)
        menu_groups.add_command(label=_("Assign groups..."), command=self.groups_add)
        menu_groups.add_command(label=_("Remove groups..."), command=self.groups_remove)
        menu_groups.add_separator()
        menu_groups.add_command(label=_("Add an attribute..."), command=self.attribs_add)
        menu_groups.add_command(label=_("Delete an attribute..."), command=self.attribs_remove)
        self.menubar.add_cascade(label=_("Groups and attributes"), menu=menu_groups)

        if theme_is_on():
            menus: list[tk.Menu] = [self.menubar, menu_users, menu_groups]
            set_menus(menus)

    def _setup_ui_ctrl(self):
        self.btn_add = ttk.Button(self.ctrl_frame, text=_("Add"), command=self.user_add)
        self.btn_modify = ttk.Button(self.ctrl_frame, text=_("Edit"), command=self.user_modify)
        self.btn_delete = ttk.Button(self.ctrl_frame, text=_("Delete"), command=self.user_delete)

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
            "username": {"text": _("Id"), "minwidth": 200, "stretch": False},
            "display_name": {"text": _("Display name"), "minwidth": 200, "stretch": False},
            "admin": {"text": _("Admin"), "minwidth": 75, "stretch": False},
            "groups": {"text": _("Groups"), "minwidth": 60, "stretch": True},
        }

        cust_attribs = self.users.get_cust_attribs_list()

        for attr in cust_attribs:
            cols[CUSTOM_ATTR_PREFIX + attr] = {"text": attr, "minwidth": 60, "stretch": False}

        if self.pwd_infos:
            pwd_related = {"auth_type": {"text": _("Auth"), "minwidth": 20, "stretch": False}}
            items = list(cols.items())
            items[1:1] = list(pwd_related.items())
            cols = dict(items)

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
        self.tree.bind("<Double-Button-1>", lambda e: self.user_modify())
        self.tree.bind("<Button-3>", lambda e: self.menubar.tk_popup(e.x_root, e.y_root))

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
            self.tree.column(col, minwidth=attr["minwidth"], stretch=attr["stretch"])
            if col == "admin":
                self.tree.column(col, anchor=tk.CENTER)

    def tree_filter(self, cols: list[str] | None = None):
        cols = list(cols) if cols else list(self.tree["columns"])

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
                self.sort_symbols = ("\U000025b3", "\U000025bd")  # on self: tree_autosize() takes them into account
                title = f"{title} {self.sort_symbols[0]}" if not reverse else f"{title} {self.sort_symbols[1]}"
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

        overlay = MsgOverlay.display(self, _("Loading the users..."), 1500)
        self.lock_ui()

        def worker():
            users: list[User] = []
            try:
                users: list[User] = self.users.get_all_users()
            finally:
                # send the end message, to update the UI and finish in the main thread
                result_queue.put(users)

        def refresh_end(users: list[User]):
            try:
                cols = self._tree_cols()

                self.tree.delete(*self.tree.get_children())
                self.tree.delete(*self.detached_items)
                self.detached_items = set()
                self.groups = self.users.groups

                for u in users:
                    values: list = []
                    for col in cols:
                        attr_name = custom_attr_name(col)
                        value = u.attribs_cust.get(attr_name, "") if attr_name is not None else getattr(u, col, "")

                        if col == "groups":
                            assert isinstance(value, list)
                            value = "".join(f"[{group}]" for group in sorted(value) if group != "all")
                        if col == "admin":
                            value = "\U0001f5f9" if value is True else "\U000000b7"

                        values.append(value)

                    try:
                        self.tree.insert("", tk.END, iid=u.uuid, values=values)
                    except Exception as e:
                        messagebox.showerror(_("Error loading the list"), translated_msg(e))

                self.tree_sort(sort_col)
                self.tree_autosize()
                self.tree_filter()
            finally:
                overlay.hide(callback=self.unlock_ui)

            if notify_end:
                messagebox.showinfo(_("Reloading"), _("Users list reloaded"), parent=self)

        result_queue = Queue()
        Thread(target=worker, daemon=True).start()
        tk_call_when_ready(self, result_queue, refresh_end)

    def tree_autosize(self):
        sort_max_width = max([font.Font().measure(item) for item in self.sort_symbols])
        ui_utils.tree_autosize(self.tree, extra_width=sort_max_width)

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
    def user_add(self):
        UserDialog(self)

    def user_modify(self):
        items = self.tree.selection()
        if items:
            user: User | None = self.users.find_user_by_uuid(items[0])
            UserDialog(self, user)

    def user_delete(self):
        items = self.tree.selection()

        if not self._delete_confirm(items):
            return

        username_pos = list(self._tree_cols()).index("username")
        nb_ok, errors = 0, []
        for item in items:
            try:
                user: User | None = self.users.find_user_by_uuid(item)
                if user and user.exists:
                    user.delete()
                self.tree.delete(item)
                nb_ok += 1
            except (OSError, RuntimeError, LookupError) as e:
                username = self.tree.item(item, "values")[username_pos]
                error = file_error(e) if isinstance(e, OSError) else e
                errors.append(_("{description}: {error}").format(description=username, error=translated_msg(error)))

        self._delete_after_msg(nb_ok, errors)

    def _delete_confirm(self, items: tuple[str, ...]) -> bool:
        if len(items) == 0:
            return False
        elif len(items) == 1:
            item_vals = self.tree.item(items[0], "values")
            username_pos = list(self._tree_cols()).index("username")
            username = item_vals[username_pos]
            msg = _("Confirm the deletion of:\n{username}").format(username=username)
        else:
            msg = ngettext(
                "Confirm the deletion of {count} user", "Confirm the deletion of {count} users", len(items)
            ).format(count=len(items))

        return messagebox.askokcancel(title=_("Deletion"), message=msg, parent=self, icon=messagebox.WARNING)

    def _delete_after_msg(self, nb_ok: int, errors: list[str]):
        details = f"\n{errors[0]}" if len(errors) == 1 else "".join(f"\n- {error}" for error in errors)

        if nb_ok == 0:
            msg = _("No user could be deleted:") + details if errors else _("No user could be deleted")
        else:
            msg = ngettext("{count} user has been deleted", "{count} users have been deleted", nb_ok).format(
                count=nb_ok
            )
            if errors:
                msg = ngettext(
                    "{deleted} and {count} couldn't be:", "{deleted} and {count} couldn't be:", len(errors)
                ).format(deleted=msg, count=len(errors))
                msg += details

        messagebox.showinfo(title=_("Deletion"), message=msg, parent=self)

    def groups_add(self):
        items = self.tree.selection()
        if not items:
            msg = _("You must select at least 1 user to use this function")
            messagebox.showwarning(title=_("Assigning groups"), message=msg, parent=self)
        else:
            GroupsDialog.add(self, items)

    def groups_remove(self):
        items = self.tree.selection()
        if not items:
            msg = _("You must select at least 1 user to use this function")
            messagebox.showwarning(title=_("Removing groups"), message=msg, parent=self)
        else:
            GroupsDialog.remove(self, items)

    def attribs_add(self):
        AttribsDialog.modify(self)

    def attribs_remove(self):
        AttribsDialog.remove(self)

    def import_users(self):
        title = _("File to import")
        types = ((_("CSV file"), "*.csv"), (_("All files"), "*.*"))
        filename = filedialog.askopenfilename(title=title, filetypes=types, parent=self)
        if not filename:
            return

        csv_task_cfg = CsvTaskConfig(
            ui_parent=self,
            ui_lock_fn=self.lock_ui,
            ui_unlock_fn=self.unlock_ui,
            overlay_dialog_msg=_("Importing the users..."),
            overlay_dialog_wait_ms=1500,
            csv_process_fn=lambda: self.users.csv_import(filename),
            end_msgbox_title=_("Import"),
            end_msgbox_msg=_("Import of the users ended"),
            end_fn=lambda _: self.tree_refresh(),
        )

        csv_process_async(csv_task_cfg)

    def export_users(self):
        title = _("File to export")
        types = ((_("CSV file"), "*.csv"),)
        filename = filedialog.asksaveasfilename(title=title, filetypes=types, defaultextension=".csv", parent=self)
        if not filename:
            return

        csv_task_cfg = CsvTaskConfig(
            ui_parent=self,
            ui_lock_fn=self.lock_ui,
            ui_unlock_fn=self.unlock_ui,
            overlay_dialog_msg=_("Exporting the users..."),
            overlay_dialog_wait_ms=1500,
            csv_process_fn=lambda: self.users.csv_export(filename, overwrite=True, with_hashes=self.pwd_infos),
            end_msgbox_title=_("Export"),
            end_msgbox_msg=_("Export of the users ended"),
            end_fn=None,
        )

        csv_process_async(csv_task_cfg)


@dataclass
class AuthField:
    """Label and entry of a user field only meaningful with one auth type, hidden with the others"""

    label: ttk.Label
    entry: ttk.Entry | ttk.Checkbutton
    auth_type: AuthType

    def shown_for(self, auth_type: AuthType) -> bool:
        return auth_type is self.auth_type


class UserDialog(tk.Toplevel):
    def __init__(self, parent: UsersWindow, user: User | None = None):
        super().__init__(master=parent)
        self.parent: UsersWindow = parent

        self.users: Users = self.parent.users
        self.user: User | None = user
        self.auth_values: tuple[str, ...] = tuple([str(auth) for auth in AuthType])
        self.user_modified: bool = False

        self.focus_set()
        if sys.platform == "linux":
            self.update_idletasks()  # needed to update correctly on Linux
        ui_utils.ui_disable_parent(self, self.parent)
        self.transient(self.parent)

        set_theme(self)
        self._setup_ui()
        self._events_binds()

        if self.user:
            self.set_entries()

        self.groups_set()
        self.update_auth_fields()

    # ------------------------------------------------------------------------------------------
    # UI setup
    # ------------------------------------------------------------------------------------------
    def _setup_ui(self):
        if not self.user:
            self.title(f"{APP_NAME} - {_('Add a user')}")
        else:
            self.title(f"{APP_NAME} - {_('Edit a user')}")

        self.minsize(width=400, height=425)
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
        self._setup_groups()
        self._setup_buttons()

        # size for the largest content (every auth field shown), so changing the auth type never resizes it
        self.update_idletasks()
        self.geometry(f"{self.winfo_reqwidth()}x{self.winfo_reqheight()}")

    def _setup_entries(self):
        self.entries_frame.columnconfigure(1, weight=1)

        self.entries: dict[str, tk.Variable] = {}
        self.auth_fields: dict[str, AuthField] = {}  # hidden or shown depending on the selected auth type

        # default entries
        entries_caption: dict[str, str] = {
            "username": _("Id"),
            "display_name": _("Display name"),
            "admin": _("Admin"),
        }
        entries_caption |= {CUSTOM_ATTR_PREFIX + attr: attr for attr in self.users.attribs_cust}

        # authentication related fields: label, and the auth type they're only meaningful with (None: always shown)
        auth_related: dict[str, tuple[str, AuthType | None]] = {
            "auth_type": (_("Auth type"), None),
            "password_hash": (_("Hash"), AuthType.BASIC),
            "sso_login": (_("SSO login"), AuthType.OIDC),
            "sso_linked": (_("SSO linked"), AuthType.OIDC),
        }
        if self.parent.pwd_infos:
            items_list = list(entries_caption.items())
            items_list[1:1] = [(key, caption) for key, (caption, _auth_type) in auth_related.items()]
            entries_caption = dict(items_list)

        # create widgets
        for num_row, (key, caption) in enumerate(entries_caption.items()):
            my_label = ttk.Label(self.entries_frame, text=_("{description}:").format(description=caption) + " ")

            if key == "admin":
                my_tk_var = tk.BooleanVar()
                my_entry = ttk.Checkbutton(self.entries_frame, variable=my_tk_var, onvalue=True, offvalue=False)
            elif key == "auth_type":
                my_tk_var = tk.StringVar()
                my_entry = ttk.Combobox(self.entries_frame, textvariable=my_tk_var, values=self.auth_values)
                my_entry.configure(state="readonly" if len(AuthType) > 1 else "disable")
            elif key == "sso_linked":
                # set by the first SSO login: can only be unchecked, to unlink the account
                my_tk_var = tk.BooleanVar(value=False)
                my_entry = ttk.Checkbutton(self.entries_frame, variable=my_tk_var, onvalue=True, offvalue=False)
                my_entry.configure(state="disabled")
            else:
                my_tk_var = tk.StringVar()
                my_entry = ttk.Entry(self.entries_frame, textvariable=my_tk_var)

            # define auth_type binds and widgets infos to toggle visibility depending on auth_type
            self.entries[key] = my_tk_var
            if key == "auth_type":
                my_entry.bind("<<ComboboxSelected>>", lambda _: self.auth_type_changed())
            elif key in auth_related and (field_auth_type := auth_related[key][1]) is not None:
                self.auth_fields[key] = AuthField(label=my_label, entry=my_entry, auth_type=field_auth_type)

            # display widgets
            my_label.grid(row=num_row, column=0, padx=2, pady=2, sticky="nswe")
            my_entry.grid(row=num_row, column=1, padx=2, pady=2, sticky="nswe")

    def _setup_groups(self):
        self.groups_frame.columnconfigure(0, weight=1)
        self.groups_frame.rowconfigure(1, weight=1)

        title_label = ttk.Label(self.groups_frame, text=_("Groups:"))
        self.new_grp = ttk.Button(self.groups_frame, text="+", width=3, command=self.group_add)

        self.listbox = tk.Listbox(self.groups_frame, selectmode=tk.MULTIPLE, activestyle="none", relief="groove")
        self.listbox.configure(height=5)
        if theme_is_on():
            self.listbox.configure(selectbackground=ThemeColors.accent, selectforeground=ThemeColors.text_secondary)
        ybar = ttk.Scrollbar(self.groups_frame, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=ybar.set)

        no_all_caption = _("Restrict queries to the selected groups")
        no_all_var = tk.BooleanVar()
        no_all_entry = ttk.Checkbutton(self.groups_frame, variable=no_all_var, text=no_all_caption)
        self.entries["no_all_group"] = no_all_var

        title_label.grid(row=0, column=0, padx=2, pady=2, sticky="nswe")
        self.new_grp.grid(row=0, column=1, padx=2, pady=2, sticky="nswe")
        self.listbox.grid(row=1, column=0, columnspan=2, padx=2, pady=2, sticky="nswe")
        ybar.grid(row=1, column=1, sticky="nse")
        no_all_entry.grid(row=2, column=0, columnspan=2, padx=2, pady=2, sticky="nswe")

    def _setup_buttons(self):
        self.buttons_frame.columnconfigure(0, weight=1)

        self.btn_save = ttk.Button(self.buttons_frame, text=_("Save"), command=self.user_save)
        self.btn_cancel = ttk.Button(self.buttons_frame, text=_("Cancel"), command=self.close)

        self.btn_save.grid(row=0, column=1, padx=2, pady=2, sticky="nse")
        self.btn_cancel.grid(row=0, column=2, padx=2, pady=2, sticky="nse")

    # ------------------------------------------------------------------------------------------
    # Event bindings
    # ------------------------------------------------------------------------------------------
    def _events_binds(self):
        self.protocol("WM_DELETE_WINDOW", self.close)  # closing the window goes through close()

    # ------------------------------------------------------------------------------------------
    # Other methods
    # ------------------------------------------------------------------------------------------
    def set_entries(self):
        if self.user is None:
            raise RuntimeError("No user selected!")

        for key, tk_var in self.entries.items():
            if (attr_name := custom_attr_name(key)) is not None:
                val = self.user.attribs_cust.get(attr_name, "")
            else:
                val = getattr(self.user, key, "")

            if key == "auth_type":  # User attr is an AuthType not a string
                val = str(val)

            tk_var.set(val)

        sso_linked = self.auth_fields.get("sso_linked")
        if sso_linked is not None and self.user.sso_linked:
            sso_linked.entry.configure(state="normal")

    def groups_set(self):
        for group in sorted(self.parent.groups):
            self.listbox.insert(tk.END, group)

        if self.user:
            for i, line in enumerate(self.listbox.get(0, tk.END)):
                if line in self.user.groups:
                    self.listbox.selection_set(i)

    def group_add(self):
        new_group = InputDialog.ask(_("New group"), _("Group to add:"), parent=self)
        ui_utils.listbox_add_sorted(self.listbox, new_group)

    def auth_type_changed(self):
        self.sso_login_default()
        self.update_auth_fields()

    def update_auth_fields(self):
        """Shows only the fields meaningful with the selected auth type"""

        if "auth_type" not in self.entries:
            return  # no authentication fields displayed

        auth_type = AuthType.from_value(self.entries["auth_type"].get())

        for field in self.auth_fields.values():
            show = auth_type is not None and field.shown_for(auth_type)
            if show:
                field.label.grid()
                field.entry.grid()
            else:
                field.label.grid_remove()
                field.entry.grid_remove()

    def sso_login_default(self):
        """An OIDC account always has an SSO login: its Id unless another one is declared"""

        if "sso_login" not in self.entries:
            return

        is_oidc = AuthType.from_value(self.entries["auth_type"].get()) is AuthType.OIDC
        if is_oidc and not self.entries["sso_login"].get().strip():
            self.entries["sso_login"].set(self.entries["username"].get().strip())

    def user_save(self):
        if self.user:
            user = self.user
        else:
            user: User = User(self.users, detect_user=False)

        overlay = MsgOverlay.display(self, _("Saving..."), 0)

        # update the infos of the user
        for key, tk_var in self.entries.items():
            val = tk_var.get()
            if key == "auth_type":
                user.auth_type = AuthType.from_value(val) or AuthType.NONE
            elif key == "sso_linked":
                continue  # read-only, unchecking it unlinks the account (below)
            elif (attr_name := custom_attr_name(key)) is not None:
                user.attribs_cust[attr_name] = val
            else:
                setattr(user, key, val)

        if "sso_linked" in self.entries and user.sso_linked and not self.entries["sso_linked"].get():
            user.sso_unlink()

        user.groups = [self.listbox.get(line) for line in self.listbox.curselection()]

        # save the infos
        def worker():
            msg: str = ""
            try:
                user.save()
            except Exception as e:
                msg = _("Unexpected error while saving:\n{error}").format(error=translated_msg(e))
            finally:
                result_queue.put(msg)

        def save_end(error_msg: str = ""):
            overlay.hide()

            if error_msg:
                messagebox.showerror(title=_("Saving error"), message=error_msg, parent=self)
            else:
                self.user_modified = True
                self.close()

        result_queue = Queue()
        Thread(target=worker, daemon=True).start()
        tk_call_when_ready(self, result_queue, save_end)

    def close(self, _: Event | None = None):
        ui_utils.ui_undisable_parent(self, self.parent)

        if self.user_modified:
            self.parent.tree_refresh(notify_end=False)
        self.parent.focus_set()

        self.destroy()


class GroupsDialog(tk.Toplevel):
    @classmethod
    def add(cls, parent: UsersWindow, uuids: tuple[str, ...]):
        dialog = GroupsDialog(parent=parent, uuids=uuids, remove_mode=False)
        dialog.wait_window()
        return

    @classmethod
    def remove(cls, parent: UsersWindow, uuids: tuple[str, ...]):
        dialog = GroupsDialog(parent=parent, uuids=uuids, remove_mode=True)
        dialog.wait_window()
        return

    def __init__(self, parent: UsersWindow, uuids: tuple[str, ...], remove_mode: bool = False):
        super().__init__(master=parent)
        self.parent: UsersWindow = parent
        self.users: Users = self.parent.users
        self.uuids: tuple[str, ...] = uuids

        self.focus_set()
        ui_utils.ui_disable_parent(self, self.parent)
        self.transient(self.parent)

        self.remove_mode: bool = remove_mode

        set_theme(self)
        self._setup_ui()
        self._events_binds()

        self.groups_set()

    # ------------------------------------------------------------------------------------------
    # UI setup
    # ------------------------------------------------------------------------------------------
    def _setup_ui(self):
        count = len(self.uuids)
        if not self.remove_mode:
            title = ngettext("Assign groups ({count} user)", "Assign groups ({count} users)", count)
        else:
            title = ngettext("Remove groups ({count} user)", "Remove groups ({count} users)", count)
        self.title(f"{APP_NAME} - {title.format(count=count)}")

        self.minsize(width=400, height=100)
        self.geometry(f"+{self.parent.winfo_x() + 200}+{self.parent.winfo_y() + 150}")
        self.resizable(True, True)

        self.groups_frame = ttk.Frame(self, padding=2, borderwidth=2)
        self.buttons_frame = ttk.Frame(self, padding=2, borderwidth=2)

        self.groups_frame.grid(row=0, column=0, padx=0, pady=0, sticky="nswe")
        self.buttons_frame.grid(row=1, column=0, padx=0, pady=0, sticky="nswe")

        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)

        self._setup_groups()
        self._setup_buttons()

    def _setup_groups(self):
        self.groups_frame.columnconfigure(0, weight=1)
        self.groups_frame.rowconfigure(1, weight=1)

        if not self.remove_mode:
            title_text = _("Select the groups to assign:")
            select_bg_color = "#B4FFB4"
        else:
            title_text = _("Select the groups to remove:")
            select_bg_color = "#FFC8C8"

        title_label = ttk.Label(self.groups_frame, text=title_text)
        self.new_grp = ttk.Button(self.groups_frame, text="+", width=3, command=self.group_add)

        self.listbox = tk.Listbox(self.groups_frame, selectmode=tk.MULTIPLE, activestyle="none", relief="groove")
        if theme_is_on():
            self.listbox.configure(selectbackground=ThemeColors.accent, selectforeground=ThemeColors.text_secondary)
        ybar = ttk.Scrollbar(self.groups_frame, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=ybar.set)
        self.listbox.configure(selectbackground=select_bg_color, selectforeground="black")

        title_label.grid(row=0, column=0, padx=2, pady=2, sticky="nswe")
        if not self.remove_mode:
            self.new_grp.grid(row=0, column=1, padx=2, pady=2, sticky="nswe")
        self.listbox.grid(row=1, column=0, columnspan=2, padx=2, pady=2, sticky="nswe")
        ybar.grid(row=1, column=1, sticky="nse")

    def _setup_buttons(self):
        self.buttons_frame.columnconfigure(0, weight=1)

        save_txt = _("Assign") if not self.remove_mode else _("Remove")
        self.btn_save = ttk.Button(self.buttons_frame, text=save_txt, command=self.users_update_groups)
        self.btn_cancel = ttk.Button(self.buttons_frame, text=_("Cancel"), command=self.close)

        self.btn_save.grid(row=0, column=1, padx=2, pady=2, sticky="nse")
        self.btn_cancel.grid(row=0, column=2, padx=2, pady=2, sticky="nse")

    # ------------------------------------------------------------------------------------------
    # Event bindings
    # ------------------------------------------------------------------------------------------
    def _events_binds(self):
        self.protocol("WM_DELETE_WINDOW", self.close)  # closing the window goes through close()

    # ------------------------------------------------------------------------------------------
    # Other methods
    # ------------------------------------------------------------------------------------------
    def groups_set(self):
        for group in sorted(self.parent.groups):
            self.listbox.insert(tk.END, group)

    def group_add(self):
        new_group = InputDialog.ask(_("New group"), _("Group to add:"), parent=self)
        ui_utils.listbox_add_sorted(self.listbox, new_group)

    def users_update_groups(self):
        groups = [self.listbox.get(line) for line in self.listbox.curselection()]

        if not groups:
            msg = _("No group to assign selected!") if not self.remove_mode else _("No group to remove selected!")
            messagebox.showerror(title=_("Editing error"), message=msg, parent=self)
            return

        if not self.remove_mode:
            self.users.users_add_groups(self.uuids, groups)
        else:
            self.users.users_remove_groups(self.uuids, groups)

        self.close(refresh_tree=True)

    def close(self, _: Event | None = None, refresh_tree: bool = False):
        ui_utils.ui_undisable_parent(self, self.parent)

        if refresh_tree:
            self.parent.tree_refresh()
        self.parent.focus_set()

        self.destroy()


class AttribsDialog(tk.Toplevel):
    @classmethod
    def modify(cls, parent: UsersWindow):
        dialog = AttribsDialog(parent=parent, remove_mode=False)
        dialog.wait_window()
        return

    @classmethod
    def remove(cls, parent: UsersWindow):
        dialog = AttribsDialog(parent=parent, remove_mode=True)
        dialog.wait_window()
        return

    def __init__(self, parent: UsersWindow, remove_mode: bool = False):
        super().__init__(master=parent)
        self.parent: UsersWindow = parent
        self.users: Users = self.parent.users

        self.focus_set()
        ui_utils.ui_disable_parent(self, self.parent)
        self.transient(self.parent)

        self.remove_mode: bool = remove_mode

        set_theme(self)
        self._setup_ui()
        self._events_binds()

        if self.remove_mode:
            self.attribs_set()

    # ------------------------------------------------------------------------------------------
    # UI setup
    # ------------------------------------------------------------------------------------------
    def _setup_ui(self):
        if not self.remove_mode:
            self.title(f"{APP_NAME} - {_('Edit attributes')}")
        else:
            self.title(f"{APP_NAME} - {_('Delete attributes')}")

        self.minsize(width=400, height=100)
        self.geometry(f"+{self.parent.winfo_x() + 200}+{self.parent.winfo_y() + 150}")
        self.resizable(True, True)

        self.attribs_frame = ttk.Frame(self, padding=2, borderwidth=2)
        self.buttons_frame = ttk.Frame(self, padding=2, borderwidth=2)

        self.attribs_frame.grid(row=0, column=0, padx=0, pady=0, sticky="nswe")
        self.buttons_frame.grid(row=1, column=0, padx=0, pady=0, sticky="nswe")

        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)

        self._setup_attribs()
        self._setup_buttons()

    def _setup_attribs(self):
        self.attribs_frame.columnconfigure(0, weight=1)
        self.attribs_frame.rowconfigure(1, weight=1)

        if not self.remove_mode:
            title_text = _("Select the attributes to add:")
            select_bg_color = "#B4FFB4"
        else:
            title_text = _("Select the attributes to delete:")
            select_bg_color = "#FFC8C8"

        title_label = ttk.Label(self.attribs_frame, text=title_text)
        self.new_attrib = ttk.Button(self.attribs_frame, text="+", width=3, command=self.attrib_add)

        self.listbox = tk.Listbox(self.attribs_frame, selectmode=tk.MULTIPLE, activestyle="none", relief="groove")
        if theme_is_on():
            self.listbox.configure(selectbackground=ThemeColors.accent, selectforeground=ThemeColors.text_secondary)
        ybar = ttk.Scrollbar(self.attribs_frame, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=ybar.set)
        self.listbox.configure(selectbackground=select_bg_color, selectforeground="black")

        title_label.grid(row=0, column=0, padx=2, pady=2, sticky="nswe")
        if not self.remove_mode:
            self.new_attrib.grid(row=0, column=1, padx=2, pady=2, sticky="nswe")
        self.listbox.grid(row=1, column=0, columnspan=2, padx=2, pady=2, sticky="nswe")
        ybar.grid(row=1, column=1, sticky="nse")

    def _setup_buttons(self):
        self.buttons_frame.columnconfigure(0, weight=1)

        save_txt = _("Add") if not self.remove_mode else _("Delete")
        self.btn_save = ttk.Button(self.buttons_frame, text=save_txt, command=self.users_update_attribs)
        self.btn_cancel = ttk.Button(self.buttons_frame, text=_("Cancel"), command=self.close)

        self.btn_save.grid(row=0, column=1, padx=2, pady=2, sticky="nse")
        self.btn_cancel.grid(row=0, column=2, padx=2, pady=2, sticky="nse")

    # ------------------------------------------------------------------------------------------
    # Event bindings
    # ------------------------------------------------------------------------------------------
    def _events_binds(self):
        self.protocol("WM_DELETE_WINDOW", self.close)  # closing the window goes through close()

    # ------------------------------------------------------------------------------------------
    # Other methods
    # ------------------------------------------------------------------------------------------
    def attribs_set(self):
        for attrib in sorted(self.parent.users.attribs_cust):
            self.listbox.insert(tk.END, attrib)

    def attrib_add(self):
        new_list: list[str] = self.listbox.get(0, tk.END)
        curr_attribs: list[str] = self.parent.users.attribs_cust

        new_attrib = InputDialog.ask(_("New attribute"), _("Attribute to add:"), parent=self)

        if not new_attrib or any(new_attrib.lower() == attrib.lower() for attrib in new_list):
            return
        elif any(new_attrib.lower() == attrib.lower() for attrib in curr_attribs):
            msg = _("{attribute} already exists.").format(attribute=new_attrib)
            messagebox.showerror(title=_("Error adding the attribute"), message=msg, parent=self)
            return
        elif UserField.is_reserved_name(new_attrib):
            msg = _("{attribute} is reserved internally.").format(attribute=new_attrib)
            messagebox.showerror(title=_("Error adding the attribute"), message=msg, parent=self)
            return

        pos = 0
        for line in new_list:
            if new_attrib > line:
                pos += 1
            else:
                break

        self.listbox.insert(pos, new_attrib)
        self.listbox.selection_set(pos)

    def users_update_attribs(self):
        attribs = [self.listbox.get(line) for line in self.listbox.curselection()]

        if not attribs:
            msg = _("No attribute to add selected!") if not self.remove_mode else _("No attribute to remove selected!")
            messagebox.showerror(title=_("Editing error"), message=msg, parent=self)
            return

        if not self.remove_mode:
            self.users.modify_custom_attribs(attribs)
        else:
            self.users.remove_custom_attribs(attribs)

        self.close(refresh_tree=True)

    def close(self, _: Event | None = None, refresh_tree: bool = False):
        ui_utils.ui_undisable_parent(self, self.parent)

        if refresh_tree:
            self.parent.tree_cols_config()
            self.parent.tree_refresh()
        self.parent.focus_set()

        self.destroy()


if __name__ == "__main__":
    kee = Kee()
    users = Users(kee)
    my_app = UsersWindow(users, pwd_infos=True)
    my_app.mainloop()
