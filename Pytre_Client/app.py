import logging
import subprocess
import sys
import tkinter as tk
import traceback
from collections.abc import Callable
from pathlib import Path
from queue import Queue as ThreadQueue
from threading import Thread
from tkinter import Event as tkEvent, font, messagebox, ttk
from types import TracebackType

from Pytre_Client import ui_utils
from Pytre_Client.app_about import AboutWindow
from Pytre_Client.app_console import ConsoleWindow
from Pytre_Client.app_csv_picker import CsvPresetPicker
from Pytre_Client.app_debug import DebugWindow
from Pytre_Client.app_execution import QueryExecution
from Pytre_Client.app_logs import LogsWindow
from Pytre_Client.app_parameters import ParamsFrame
from Pytre_Client.app_password import PasswordWindow
from Pytre_Client.app_remotes import RemotesWindow
from Pytre_Client.app_servers import ServersWindow
from Pytre_Client.app_settings import SettingsWindow, UserPrefsWindow
from Pytre_Client.app_theme import set_menus, set_theme, theme_is_on
from Pytre_Client.app_updater import AppUpdater, cleanup_previous_update, install_update
from Pytre_Client.app_users import UsersWindow
from Pytre_Client.InputDialog import InputDialog
from Pytre_Client.MsgDialog import MsgDialog
from Pytre_Client.MsgOverlay import MsgOverlay
from Pytre_Client.remote_login import prompt_remote_credentials
from Pytre_Client.sso_login import prompt_sso_login
from Pytre_Client.ui_utils import menu_last_entry_idx, show_msg_alone
from Pytre_Client.ui_utils_thread import tk_call_when_ready
from Pytre_Client.ui_window_state import RememberedWindow
from Pytre_Core import i18n, utils
from Pytre_Core.about import APP_NAME, AppImage, AppVersion
from Pytre_Core.app_folders import UserFolderError, get_cache_folder, get_config_folder, prepare_user_folders
from Pytre_Core.context import AppContext, AppMode, UserContext, detect_client_mode
from Pytre_Core.credentials import secret_key_available
from Pytre_Core.i18n import Language, _, ngettext, translated_msg
from Pytre_Core.logs_central import ClientDriven as CentralLogs
from Pytre_Core.old_files import delete_old_files
from Pytre_Core.remote_http import RemoteAuthError, RemoteSsoRequiredError
from Pytre_Core.remotes import Remote, RemoteServer
from Pytre_Core.servers import Server
from Pytre_Core.sql_query.loader import (
    QueriesLoad,
    RemoteQueriesLoad,
    filter_queries,
    load_local_queries,
    load_remote_queries,
    orphan_queries,
)
from Pytre_Core.sql_query.query import Query
from Pytre_Core.system_errors import file_error
from Pytre_Core.updater import Updater
from Pytre_Core.user_prefs import PrefEnum, UserPrefs
from Pytre_Core.users import AuthType


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    utils.log(msg, level=level, sublogger=sublogger)


class App(tk.Toplevel):
    def __init__(self, mode: AppMode = AppMode.CLIENT) -> None:
        super().__init__()

        assert isinstance(self.master, tk.Tk)
        self.master.report_callback_exception = self.on_callback_error
        self.master.withdraw()
        self.withdraw()  # hide until initialization is complete to avoid visual artifacts

        self.console_app: ConsoleWindow = ConsoleWindow(parent=self, hide=True)

        self.app_ctx: AppContext = AppContext(mode=mode)
        self.user_ctx: UserContext = UserContext(users=self.app_ctx.users if self.app_ctx.acts_as_server else None)

        self.servers_dict: dict[str, Server | RemoteServer] = {}
        self.server_id: str = ""
        self._central_logs: CentralLogs | None = None
        self.restart_after_exit: bool = False

        self.queries_by_remote_server: dict[str, list[Query]] = {}
        self.queries_all_local: list[Query] = []
        self.queries: list[Query] = []
        self.query: Query | None = None

        self.setup_app_identity()
        self.check_database_access()
        self.ensure_admin_exists()  # in hybrid mode, create an admin if none exists

        self.query_exec: QueryExecution = QueryExecution(
            parent=self,
            app_mode=self.app_ctx.mode,
            output=self,
            user_prefs=self.user_ctx.user_prefs,
            lock_ui=lambda: self.lock_ui(query_exec=True),
            unlock_ui=lambda: self.unlock_ui(query_exec=True),
            central_logs=self.get_central_logs,
        )

        self.app_updater: AppUpdater = AppUpdater(
            parent=self,
            user_prefs=self.user_ctx.user_prefs,
            is_busy=lambda: self.query_exec.is_running,
            lock_ui=self.lock_ui,
            unlock_ui=self.unlock_ui,
            restart=self.app_exit,
        )

        self.remembered_window: RememberedWindow = RememberedWindow(self, self.user_ctx.user_prefs)

        self.setup_style()
        self.setup_ui()
        self.setup_events_binds()

        self.remembered_window.restore()  # show the window after initialization is complete

        self.check_min_version()  # exit app if not ok
        self.check_user_access()  # exit app if no access

        self._queries_first_load: bool = True
        self.refresh_queries(reload_servers=False, reload_remotes=True)

        self.cache_folder_cleanup()

    # ------------------------------------------------------------------------------------------
    # Errors and startup checks
    # ------------------------------------------------------------------------------------------
    def on_callback_error(self, exc_type: type[BaseException], exc: BaseException, tb: TracebackType | None) -> None:
        """Handles and exposes an error no callback handled."""
        details = "".join(traceback.format_exception(exc_type, exc, tb))
        log(f"Unhandled error in a callback:\n{details}", logging.ERROR)
        messagebox.showerror(title=_("Unexpected error"), message=translated_msg(exc))

    def check_database_access(self, max_attempts=5) -> None:
        if not self.app_ctx.acts_as_server:
            return

        kee = self.app_ctx.servers.kee
        if not kee.is_ko:
            return

        remaining = max_attempts
        title = _("Password")
        for _attempt in range(max_attempts):
            pwd = InputDialog.ask(title, _("The settings can't be opened!\nPassword:"), is_pwd=True)

            # if no password entered: quit
            if not pwd:
                messagebox.showerror(title, _("No password entered.\nThe application will close."))
                break
            # on database opened: done
            if kee.pwd_try(pwd):
                messagebox.showinfo(title, _("Access restored.\nThe application will close, please open it again."))
                break

            # on failure, the user can try again until no attempt is left
            remaining -= 1
            if remaining > 0:
                msg = ngettext(
                    "Invalid password!\n{remaining} try left.", "Invalid password!\n{remaining} tries left.", remaining
                ).format(remaining=remaining)
                messagebox.showerror(title=title, message=msg)
            else:
                messagebox.showerror(title, _("The settings can't be opened.\nThe application will close."))

        self.app_exit()
        raise SystemExit

    def ensure_admin_exists(self) -> None:
        if self.app_ctx.acts_as_server and not self.app_ctx.users.users_admin_exists():
            title = _("Database created")
            msg = _(
                "No administrator exists!\n"
                "You will be added as the default administrator.\n"
                "Remember to update the password and the users afterwards."
            )
            messagebox.showinfo(title=title, message=msg)

            self.user_ctx.user.admin = True

            try:
                self.user_ctx.user.save()
            except OSError as e:
                self.user_ctx.user.admin = False
                msg = _("Adding the administrator failed:\n{error}").format(error=translated_msg(file_error(e)))
                messagebox.showerror(title=title, message=msg)

    def check_user_access(self) -> None:
        if not self.user_ctx.user.is_authorized:
            messagebox.showerror(
                _("Error"),
                _("You are not in the list of the authorized users!\nIdentification:\n- User: {username}").format(
                    username=self.user_ctx.user.username
                ),
                parent=self,
            )
            self.app_exit()
            raise SystemExit

    def check_min_version(self) -> None:
        if not self.app_ctx.acts_as_server:
            return  # version is controlled from the queries folder, which only exists in hybrid mode

        queries_folder = Path(self.app_ctx.settings.queries_folder)
        if not queries_folder.is_dir():
            messagebox.showerror(
                _("Missing folder"),
                _("Queries folder not found:\n{folder}").format(folder=queries_folder),
                parent=self,
            )
            if not self.user_ctx.user.admin:
                self.app_exit()
                raise SystemExit
            return

        # retrieve the minimum versions required for the application and the settings
        try:
            min_app, min_settings, retrieve_failed = self.app_ctx.settings.get_min_version(queries_folder)
        except ValueError as e:
            msg = _("Error reading the minimum versions: {error}").format(error=translated_msg(e))
            messagebox.showerror(_("Error"), msg, parent=self)
            if not self.user_ctx.user.admin:
                self.app_exit()
                raise SystemExit from None
            return

        # check the settings version
        if not self.app_ctx.settings.ctrl_version(self.app_ctx.settings.settings_version, min_settings):
            messagebox.showerror(
                _("Version of settings.db"),
                _(
                    "The settings.db file used is not up to date:"
                    "\n  - Version used: {version}"
                    "\n  - Minimum version: {min_version}"
                    "\n\nPlease use an up to date settings file"
                ).format(version=self.app_ctx.settings.settings_version, min_version=min_settings),
                parent=self,
            )
            if not self.user_ctx.user.admin:
                self.app_exit()
                raise SystemExit

        # check the application version
        current_version = AppVersion.current()
        if not self.app_ctx.settings.ctrl_version(current_version.base_version, min_app):
            messagebox.showerror(
                _("Version of {app}").format(app=APP_NAME),
                _(
                    "Your version of {app} is not up to date:"
                    "\n  - Version used: {version}"
                    "\n  - Minimum version: {min_version}"
                    "\n\nPlease use an up to date version"
                ).format(app=APP_NAME, version=current_version.base_version, min_version=min_app),
                parent=self,
            )
            if not self.user_ctx.user.admin:
                self.app_exit()
                raise SystemExit

        # warn when the minimum versions are required but couldn't be retrieved
        if retrieve_failed:
            messagebox.showerror(
                _("Error reading the minimum versions"),
                _(
                    "Problem reading the information of the minimum versions required:"
                    "\n  - Minimum version of the app: {min_app}"
                    "\n  - Minimum version of the settings: {min_settings}"
                ).format(min_app=min_app, min_settings=min_settings),
                parent=self,
            )

    def cache_folder_cleanup(self) -> None:
        cache_folder = get_cache_folder()
        cache_number_of_days = self.user_ctx.user_prefs.get(PrefEnum.CACHE_DAYS)
        delete_old_files(cache_folder, age_in_days=cache_number_of_days)

    # ------------------------------------------------------------------------------------------
    # App identity, style and theme
    # ------------------------------------------------------------------------------------------
    def get_default_title(self) -> str:
        return f"{APP_NAME}"

    def setup_app_identity(self) -> None:
        self.title(self.get_default_title())

        if sys.platform == "win32":  # a standard .ico: Tk takes its 16 and 32 px images, for every window
            self.iconbitmap(default=AppImage.ICON.file())
        else:
            self.icon_imgs = (
                tk.PhotoImage(file=AppImage.FULL.file()),
                tk.PhotoImage(file=AppImage.SMALL.file()),
            )
            self.iconphoto(True, *self.icon_imgs)
            self.console_app.iconphoto(True, *self.icon_imgs)  # setting icon for console is also needed

    def setup_style(self) -> None:
        set_theme(self)
        default_font = font.nametofont("TkDefaultFont")
        self.font_family = default_font.actual("family")
        self.font_size = default_font.actual("size")

        self.s_header = "Header.TLabelframe.Label"
        ttk.Style(self).configure(self.s_header, font=(self.font_family, self.font_size, "bold"))

    # ------------------------------------------------------------------------------------------
    # UI creation
    # ------------------------------------------------------------------------------------------
    def setup_ui(self) -> None:
        self.minsize(width=1020, height=740)
        self.resizable(True, True)

        self.setup_ui_menu()
        self.setup_ui_paned_window()
        self.setup_ui_left_frame()
        self.setup_ui_right_frame()

        self.paned_window.add(self.left_frame, weight=1)
        self.paned_window.add(self.right_frame, weight=2)

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self.setup_ui_position()

    def setup_ui_menu(self) -> None:
        menubar = tk.Menu(self)
        self.config(menu=menubar)

        # query menu
        self.menu_query = tk.Menu(menubar, tearoff=False)
        self.menu_query.add_command(label=_("Execute"), state="disabled", command=self.execute_query)
        self.menu_execute_idx = menu_last_entry_idx(self.menu_query)
        self.menu_query.add_command(
            label=_("Reload"), command=lambda: self.refresh_queries(reload_servers=True, reload_remotes=True)
        )
        self.menu_reload_idx = menu_last_entry_idx(self.menu_query)
        self.menu_query.add_separator()
        self.menu_query.add_command(label=_("Logs..."), command=lambda: self.open_logs(True))
        self.menu_query.add_command(label=_("Debug..."), state="disabled", command=self.debug_query)
        self.menu_debug_idx = menu_last_entry_idx(self.menu_query)
        self.menu_query.add_separator()
        self.menu_query.add_command(
            label=_("Cache folder..."),
            command=lambda: self.open_folder(get_cache_folder()),
        )
        self.menu_query.add_separator()
        self.menu_query.add_command(label=_("Quit"), command=self.app_exit)
        menubar.add_cascade(label=_("Queries"), menu=self.menu_query)

        # user settings menu
        menu_prefs = tk.Menu(menubar, tearoff=False)
        menu_prefs.add_command(label=_("Remotes..."), command=self.manage_remotes)
        menu_prefs.add_command(label=_("User settings..."), command=self.manage_user_prefs)
        menu_prefs.add_separator()
        self.remember_window_var = tk.BooleanVar(value=self.remembered_window.enabled)
        menu_prefs.add_checkbutton(
            label=_("Remember the size and position"),
            variable=self.remember_window_var,
            command=self.toggle_remember_window,
        )
        menubar.add_cascade(label=_("Preferences"), menu=menu_prefs)

        # admin menu
        menu_admin = None
        if self.app_ctx.acts_as_server and self.user_ctx.user.admin:
            menu_admin = tk.Menu(menubar, tearoff=False)
            menu_admin.add_command(label=_("Users..."), command=self.manage_users)
            menu_admin.add_command(label=_("Servers..."), command=self.manage_servers)
            menu_admin.add_separator()
            menu_admin.add_command(label=_("General settings..."), command=self.manage_settings)
            menu_admin.add_command(label=_("Master key..."), command=self.manage_password)
            menu_admin.add_separator()

            self.menu_admin_queries = tk.Menu(menubar, tearoff=False)
            self.menu_admin_queries.add_command(
                label=_("Folder..."),
                command=lambda: self.open_folder(self.app_ctx.settings.queries_folder),
            )
            self.menu_admin_queries.add_command(label=_("Orphan list"), command=self.orphan_queries)
            self.menu_orphans_idx = menu_last_entry_idx(self.menu_admin_queries)

            menubar.add_cascade(label=_("Administration"), menu=menu_admin)
            menu_admin.add_cascade(label=_("Queries"), menu=self.menu_admin_queries)

        # about menu
        menu_about = tk.Menu(menubar, tearoff=False)
        menu_about.add_command(label=_("Open the console..."), command=self.console)
        menu_about.add_separator()
        if self.app_updater.can_update:
            menu_about.add_command(label=_("Check for updates..."), command=self.app_updater.check_manually)
        menu_about.add_command(label=_("About {app}...").format(app=APP_NAME), command=self.about_info)
        menubar.add_cascade(label="?", menu=menu_about)

        # apply theme
        if theme_is_on():
            menus: list[tk.Menu] = [menubar, self.menu_query, menu_prefs, menu_about]
            if self.user_ctx.user.admin and menu_admin is not None:
                menus.extend([menu_admin, self.menu_admin_queries])
            set_menus(menus)

    def setup_ui_paned_window(self) -> None:
        self.paned_window = ttk.PanedWindow(self, orient="horizontal")
        self.paned_window.grid(row=0, column=0, padx=5, pady=5, sticky="nswe")

    def setup_ui_left_frame(self) -> None:
        self.left_frame = ttk.Frame(self.paned_window, padding=1, borderwidth=2)
        self.left_frame.grid(row=0, column=0, padx=0, pady=0, sticky="nswe")

        self.servers_label = ttk.Label(self.left_frame, text=_("Server:"), justify=tk.LEFT)
        self.servers_cb = ttk.Combobox(self.left_frame, width=20, state="readonly")

        self.queries_filter_text = tk.StringVar()
        self.queries_label_filter = ttk.Label(self.left_frame, text=_("Filter:"), justify=tk.LEFT)
        self.queries_entry_filter = ttk.Entry(self.left_frame, textvariable=self.queries_filter_text, width=25)
        self.queries_btn_refresh = ttk.Button(
            self.left_frame,
            text="\U00002b6e",
            width=4,
            command=lambda: self.refresh_queries(reload_servers=True, reload_remotes=True),
        )

        self.queries_tree = ttk.Treeview(self.left_frame, columns=(1, 2), show="headings", selectmode="browse")
        self.queries_tree.heading(1, text=_("Code"))
        self.queries_tree.heading(2, text=_("Description"))
        self.queries_tree.column(1, width=100, stretch=False)
        self.queries_tree.column(2, width=250, stretch=True)

        self.queries_tree_scrollbar_y = ttk.Scrollbar(
            self.left_frame, orient="vertical", command=self.queries_tree.yview
        )
        self.queries_tree["yscrollcommand"] = self.queries_tree_scrollbar_y.set

        # layout of the widgets in the frame
        self.servers_label.grid(row=0, column=0, padx=2, pady=2, sticky="nswe")
        self.servers_cb.grid(row=0, column=1, padx=2, pady=2, sticky="nswe")
        self.queries_label_filter.grid(row=0, column=2, padx=2, pady=2, sticky="nswe")
        self.queries_entry_filter.grid(row=0, column=3, columnspan=3, padx=2, pady=2, sticky="nswe")
        self.queries_btn_refresh.grid(row=0, column=6, columnspan=2, padx=2, pady=2, sticky="nswe")
        self.queries_tree.grid(row=1, column=0, columnspan=8, padx=2, pady=2, sticky="nswe")
        self.queries_tree_scrollbar_y.grid(row=1, column=7, sticky="nse")

        # weights of the rows and columns
        self.left_frame.rowconfigure(1, weight=1)
        self.left_frame.columnconfigure(1, weight=1)
        self.left_frame.columnconfigure(3, weight=5)

    def setup_ui_right_frame(self) -> None:
        self.right_frame = ttk.Frame(self.paned_window, padding=0, borderwidth=2)
        self.right_frame.grid(row=0, column=1, padx=0, pady=0, sticky="nswe")
        self.right_frame.rowconfigure(0, weight=1)
        self.right_frame.columnconfigure(0, weight=1)

        self.setup_ui_right_panned()

        self.setup_ui_params()
        self.setup_ui_output_and_btn()

        self.right_panned.add(self.params_frame, weight=1)
        self.right_panned.add(self.output_and_btn_frame, weight=0)

    def setup_ui_right_panned(self) -> None:
        self.right_panned = ttk.PanedWindow(self.right_frame, orient="vertical")
        self.right_panned.grid(row=0, column=0, padx=0, pady=0, sticky="nswe")
        self.right_panned.rowconfigure(0, weight=1)
        self.right_panned.columnconfigure(0, weight=1)

    def setup_ui_params(self) -> None:
        self.params_frame = ParamsFrame(self.right_panned, output=self, title_style=self.s_header)
        self.params_frame.grid(row=0, column=0, padx=0, pady=0, sticky="nswe")

    def setup_ui_output_and_btn(self) -> None:
        self.output_and_btn_frame = ttk.Frame(self.right_panned, borderwidth=0)
        self.output_and_btn_frame.grid(row=1, column=0, padx=0, pady=0, sticky="nswe")

        self.setup_ui_output()
        self.setup_ui_btn()

        self.output_and_btn_frame.rowconfigure(0, weight=1)
        self.output_and_btn_frame.rowconfigure(1, weight=0)
        self.output_and_btn_frame.columnconfigure(0, weight=1)

    def setup_ui_output(self) -> None:
        self.output_frame = ttk.LabelFrame(self.output_and_btn_frame, borderwidth=2)
        self.output_label = ttk.Label(self.output_frame, text=_("Messages / Execution window"), style=self.s_header)
        self.output_frame.config(labelwidget=self.output_label)

        self.output_frame.grid(row=0, column=0, padx=0, pady=0, sticky="nswe")

        self.output_textbox = tk.Text(
            self.output_frame,
            width=75,
            height=7,
            wrap="word",
            state="disabled",
            font=(font.nametofont("TkDefaultFont").actual("family"), self.font_size),
        )
        self.output_textbox_scrollbar = ttk.Scrollbar(
            self.output_frame,
            orient="vertical",
            command=self.output_textbox.yview,
        )
        self.output_textbox["yscrollcommand"] = self.output_textbox_scrollbar.set
        self.output_textbox.see("1.0")

        self.output_textbox.grid(row=0, column=0, padx=2, pady=0, sticky="nswe")
        self.output_textbox_scrollbar.grid(row=0, column=1, sticky="nse")

        # configure weight
        self.output_frame.rowconfigure(0, weight=1)
        self.output_frame.columnconfigure(0, weight=1)
        self.output_frame.columnconfigure(1, weight=0)

        # add context menu
        ui_utils.textbox_ctx_menu(self.output_textbox)

    def setup_ui_btn(self) -> None:
        self.btn_frame = ttk.Frame(self.output_and_btn_frame, borderwidth=2)
        self.btn_frame.grid(row=1, column=0, padx=0, pady=0, sticky="nswe")

        self.btn_log = ttk.Button(self.btn_frame, text="\U0001f56e", width=5, command=self.open_logs)
        self.csv_picker = CsvPresetPicker(self.btn_frame, user_prefs=self.user_ctx.user_prefs, output=self)
        self.btn_execute = ttk.Button(self.btn_frame, text=_("Execute"), state="disable", command=self.execute_query)
        self.btn_debug = ttk.Button(self.btn_frame, text=_("Debug"), state="disable", command=self.debug_query)

        self.btn_log.grid(row=0, column=0, padx=2, pady=0, sticky="nswe")
        self.csv_picker.grid(row=0, column=1, columnspan=3, padx=2, pady=0, sticky="nsw")
        self.btn_execute.grid(row=0, column=5, padx=2, pady=0, sticky="nswe")
        self.btn_debug.grid(row=0, column=6, padx=2, pady=0, sticky="nswe")

        # weights of the rows and columns
        self.btn_frame.rowconfigure(0, weight=1)
        for column in range(self.btn_frame.grid_size()[0]):
            my_weight = 1 if column == 4 else 0
            self.btn_frame.columnconfigure(column, weight=my_weight)

    def setup_ui_position(self) -> None:
        if sys.platform != "win32":
            self.geometry("1100x750")

        ui_utils.ui_center(self)

    # ------------------------------------------------------------------------------------------
    # Event bindings
    # ------------------------------------------------------------------------------------------
    def setup_events_binds(self) -> None:
        self.servers_cb.bind("<<ComboboxSelected>>", lambda _: self.queries_filter())
        self.servers_cb.bind("<FocusOut>", lambda _: self.servers_cb.selection_clear())
        self.queries_entry_filter.bind("<KeyRelease>", lambda _: self.queries_filter(self.queries_filter_text.get()))
        self.queries_tree.bind("<<TreeviewSelect>>", self.tree_selection_change)

        self.bind("<Control-f>", lambda _: self.queries_filter_focus())
        self.protocol("WM_DELETE_WINDOW", self.app_exit)  # end the program when the window is closed

    # ------------------------------------------------------------------------------------------
    # Lock / Unlock UI
    # ------------------------------------------------------------------------------------------
    def lock_ui(self, query_exec: bool = False) -> None:
        if query_exec:
            self.menu_query.entryconfig(self.menu_execute_idx, label=_("Stop"))
            self.btn_execute["text"] = _("Stop")

        self.menu_query.entryconfig(self.menu_reload_idx, state="disable")

        if self.user_ctx.user.admin:
            self.menu_admin_queries.entryconfig(self.menu_orphans_idx, state="disable")

        self.servers_cb["state"] = "disable"
        self.queries_entry_filter["state"] = "disable"
        self.queries_btn_refresh["state"] = "disable"
        self.queries_tree["selectmode"] = "none"
        self.params_frame.set_enabled(False)
        self.csv_picker.set_enabled(False)

    def unlock_ui(self, query_exec: bool = False) -> None:
        if query_exec:
            self.menu_query.entryconfig(self.menu_execute_idx, label=_("Execute"))
            self.btn_execute["text"] = _("Execute")

        self.menu_query.entryconfig(self.menu_reload_idx, state="normal")

        if self.user_ctx.user.admin:
            self.menu_admin_queries.entryconfig(self.menu_orphans_idx, state="normal")

        self.servers_cb["state"] = "readonly"
        self.queries_entry_filter["state"] = "enable"
        self.queries_btn_refresh["state"] = "enable"
        self.queries_tree["selectmode"] = "browse"
        self.params_frame.set_enabled(True)
        self.csv_picker.set_enabled(True)

    # ------------------------------------------------------------------------------------------
    # Loading of the queries, the servers and the logins to the remotes
    # ------------------------------------------------------------------------------------------
    def refresh_queries(
        self,
        reload_servers: bool = False,
        reload_remotes: bool = False,
        remote_server: RemoteServer | None = None,
        hide_end_msg: bool = False,
    ) -> None:
        """If `remote_server` is given, `reload_servers` / `reload_remotes` are ignored and refresh_servers()
        is skipped (the servers list itself isn't touched). Only that remote server's own queries
        are fetched via a HTTP call that always happens regardless of any cache."""

        overlay = MsgOverlay.display(self, _("Loading the queries..."), 1500)

        self.lock_ui()
        self.params_frame.clear()
        self.query = None
        self.output_msg("")
        self.queries_filter_text.set("")

        remote_target = remote_server
        refresh_local = remote_server is None and self.app_ctx.acts_as_server
        at_startup = self._queries_first_load
        first_remote_load = remote_server is not None and remote_server.id not in self.queries_by_remote_server

        if not remote_server:
            self.refresh_servers(reload_servers, reload_remotes)
            if reload_remotes:
                self.queries_by_remote_server = {}  # reset remotes queries cache
                current_server = self.servers_dict.get(self.server_id)
                remote_target = current_server if isinstance(current_server, RemoteServer) else None

        def worker() -> None:
            local_load: QueriesLoad | None = None
            remote_load: RemoteQueriesLoad | None = None

            if refresh_local:
                local_load = load_local_queries(self.app_ctx, self.user_ctx, self.app_ctx.settings.queries_folder)

            if remote_target:
                remote_load = load_remote_queries(self.app_ctx, self.user_ctx, remote_target)

            result_queue.put((local_load, remote_load))  # back to the main thread to update the UI

        def refresh_end(local_load: QueriesLoad | None, remote_load: RemoteQueriesLoad | None) -> None:
            self._queries_load_store(local_load, remote_load)  # update queries lists and reload

            if self._queries_first_load:  # tells a client without any remote how to add one and offers the logins
                self._queries_after_first_load()

            self._queries_load_show_errors(local_load, remote_load, reload_remotes)

            overlay.hide(callback=self.unlock_ui)

            if not hide_end_msg:
                self._queries_load_end_dialog(remote_load, at_startup, first_remote_load)

        result_queue = ThreadQueue()
        Thread(target=worker, daemon=True).start()
        tk_call_when_ready(self, result_queue, refresh_end)

    def _queries_load_store(self, local_load: QueriesLoad | None, remote_load: RemoteQueriesLoad | None) -> None:
        """Keeps the queries loaded, the remote ones by remote server, then lists those of the server selected"""
        if local_load:
            self.queries_all_local = local_load.queries

        if remote_load:
            self.queries_by_remote_server[remote_load.remote_server.id] = remote_load.queries

        self.queries_filter()
        self.tree_autosize()

    def _queries_after_first_load(self) -> None:
        """Once the queries are loaded at startup: tells a client without any remote how to add one, then offers the
        logins the remotes ask for and checks for app updates"""
        self._queries_first_load = False

        if not self.app_ctx.acts_as_server and not self.user_ctx.remotes.remotes_dict:
            self.output_msg(_("No remote, add one: Preferences -> Remotes...") + "\n", "end")

        self.after_idle(lambda: self._ask_for_remote_logins(on_end=self.app_updater.check_at_startup))

    def _queries_load_show_errors(
        self, local_load: QueriesLoad | None, remote_load: RemoteQueriesLoad | None, reload_remotes: bool
    ) -> None:
        """Writes in the output what went wrong: the queries not loaded, the remotes unable to give their servers
        when reloaded, the remote server unable to answer"""
        errors = (local_load.errors if local_load else []) + (remote_load.errors if remote_load else [])
        errors_msg = [translated_msg(error) for error in errors]

        if reload_remotes:
            remotes = self.user_ctx.remotes.remotes_dict.values()
            errors_msg += [translated_msg(r.last_error) for r in remotes if r.last_error]

        if remote_load and remote_load.remote_error:
            errors_msg.append(remote_load.remote_error_msg)

        if errors_msg:
            self.output_msg("\n".join(errors_msg))

    def _queries_load_end_dialog(
        self,
        remote_load: RemoteQueriesLoad | None,
        at_startup: bool,
        first_remote_load: bool,
    ) -> None:
        """Ends a load with a dialog: the login a remote server asks for, its error, or the queries reloaded.
        Not for a load at startup or the first one of a remote server, that the user didn't ask for"""

        if remote_load and remote_load.remote_error:
            if at_startup and isinstance(remote_load.remote_error, RemoteAuthError):
                pass  # offered with the other remotes asking for a login, see _ask_for_remote_logins()
            elif isinstance(remote_load.remote_error, RemoteSsoRequiredError):

                def reload_once_signed_in(ok: bool) -> None:
                    return self.refresh_queries(remote_server=remote_load.remote_server) if ok else None

                prompt_sso_login(self, remote_load.remote_server.remote, on_done=reload_once_signed_in)
            elif isinstance(remote_load.remote_error, RemoteAuthError):
                self._ask_for_remote_credentials_and_reload(remote_load.remote_server)
            else:
                messagebox.showerror(_("Reloading"), remote_load.remote_error_msg, parent=self)
        elif not at_startup and not first_remote_load:
            messagebox.showinfo(_("Reloading"), _("Queries reloaded"), parent=self)

    def _ask_for_remote_credentials_and_reload(self, remote_server: RemoteServer) -> None:
        """Asks for the credentials of the remote of `remote_server`, then reloads its queries unless the dialog was
        dismissed"""
        if prompt_remote_credentials(remote_server.remote, self):
            self.refresh_queries(remote_server=remote_server)

    def _ask_for_remote_logins(self, on_end: Callable[[], None]) -> None:
        """Offers in a single question to log in to the remotes asking for it, see Remotes.asking_for_login(), then
        calls `on_end` once the question and the logins are over"""
        remotes = self.user_ctx.remotes.asking_for_login()
        if not remotes:
            on_end()
            return

        names = "\n".join(f"- {r.address.description_for_ui}" for r in remotes)
        msg = ngettext(
            "{count} remote asks for a login:\n{names}", "{count} remotes ask for a login:\n{names}", len(remotes)
        ).format(count=len(remotes), names=names)
        buttons = (_("Log in"), _("Ignore"), _("Don't ask again"))
        answer = MsgDialog.ask(_("Login to the remotes"), msg, buttons, parent=self)

        if answer == buttons[0]:
            self._run_remote_logins(remotes, on_end)
            return

        if answer == buttons[2]:
            for r in remotes:
                r.address.ask_for_login = False
            self.user_ctx.remotes.save_remotes()
            msg = _("Login at startup turned off, can be turned on again in Preferences -> Remotes...")
            self.output_msg(msg + "\n", "end")

        on_end()

    def _run_remote_logins(self, remotes: list[Remote], on_end: Callable[[], None], logged_in: bool = False) -> None:
        """Logs in to the first of `remotes` then to the next ones, each login cancellable, and reloads the remotes
        once at the end if any login succeeded"""
        if not remotes:
            if logged_in:
                self.refresh_queries(reload_remotes=True, hide_end_msg=True)
            on_end()
            return

        remote, others = remotes[0], remotes[1:]
        if remote.address.auth_method is AuthType.OIDC:
            prompt_sso_login(self, remote, on_done=lambda ok: self._run_remote_logins(others, on_end, logged_in or ok))
        else:
            ok = prompt_remote_credentials(remote, parent=self)
            self._run_remote_logins(others, on_end, logged_in or ok)

    def refresh_servers(self, reload_servers: bool = False, reload_remotes: bool = False) -> None:
        # refresh servers_dict with local and remote servers
        local_servers: dict = {}
        if self.app_ctx.acts_as_server:
            grp_authorized = self.user_ctx.user.groups if not self.user_ctx.user.admin else None
            local_servers: dict = self.app_ctx.servers.get_all_servers(reload_servers, grp_authorized)

        remote_servers: dict[str, RemoteServer] = self.user_ctx.remotes.get_all_servers(reload=reload_remotes)

        self.servers_dict = local_servers | remote_servers

        # build server names and ids list to allow finding a default selection
        servers_name: list[str] = []
        for k, v in self.servers_dict.items():
            name = v.description or k
            if isinstance(v, RemoteServer):
                name += " " + _("(r: {remote})").format(remote=v.address.description_for_ui)  # r for remote
            servers_name.append(name)

        servers_id = list(self.servers_dict.keys())

        # update servers selection list and determine which one to select by default
        self.servers_cb["values"] = tuple(servers_name)
        if self.servers_dict:
            if self.servers_cb.current() == -1:
                self.server_id = self.user_ctx.user_prefs.get(PrefEnum.LAST_SERVER)

            pos = servers_id.index(self.server_id) if self.server_id in servers_id else 0
            self.server_id = servers_id[pos]
            self.servers_cb.set(servers_name[pos])

        # hide servers selection if no more than one server available
        # or display it if it was hidden and there is more than one server
        if len(self.servers_dict) <= 1:
            self.servers_label.grid_remove()
            self.servers_cb.grid_remove()
            self.left_frame.columnconfigure(1, weight=0)
        else:
            self.servers_label.grid()
            self.servers_cb.grid()
            self.left_frame.columnconfigure(1, weight=1)

    # ------------------------------------------------------------------------------------------
    # Actions of the menus and buttons
    # ------------------------------------------------------------------------------------------
    def execute_query(self) -> None:
        if self.query is None:
            messagebox.showwarning(_("Warning"), _("No query selected!"), parent=self)
            return

        if self.query_exec.is_running:  # if a query is already running stop it
            self.query_exec.request_stop()
            return

        self.output_msg("")
        if self.params_frame.read_values():
            self.query_exec.start(self.server_id, self.query)
        else:
            self.output_msg(_("Unable to execute, as long as some parameters are not valid:") + "\n", "1.0", "1.0")

    def get_central_logs(self) -> CentralLogs | None:
        if self._central_logs:
            return self._central_logs
        elif self.app_ctx.acts_as_server and self.app_ctx.settings.logs_are_on:
            logs_folder = self.app_ctx.settings.logs_folder
            self._central_logs = CentralLogs(logs_folder)

            return self._central_logs

        return None

    def toggle_remember_window(self) -> None:
        """Saves at once whether the window is remembered: unchecked, it's forgotten when the app closes"""
        self.user_ctx.user_prefs.set(PrefEnum.WINDOW_REMEMBER, self.remember_window_var.get())

    def restart(self) -> None:
        """Ends the app, started again once its window is closed: a language chosen applies from then. Not during
        an execution, which would be stopped: the language then applies at the next start."""
        if self.query_exec.is_running:
            msg = _("An execution is running: the language will apply at the next start.")
            messagebox.showinfo(APP_NAME, msg, parent=self)
            return

        self.restart_after_exit = True
        self.app_exit()

    def app_exit(self, event: tkEvent | None = None) -> None:
        if logs := self.get_central_logs():
            logs.stop()

        # update user_prefs then save it before closing the app
        self.remembered_window.remember()
        self.user_ctx.user_prefs.set(PrefEnum.LAST_SERVER, self.server_id, save=False)
        self.user_ctx.user_prefs.save()

        # hide the console if it was open, before the wait below: it's destroyed with this window
        self.console_app.app_exit()

        # hide the window, then wait a few seconds for a running execution to stop cleanly, and kill it if it couldn't
        self.withdraw()
        self.query_exec.shutdown()

        self.destroy()
        self.quit()

    def open_folder(self, folder: str | Path) -> None:
        """Opens `folder` in the file manager. For the cache folder, selects the last extracted file if
        it still exists"""
        cache_folder = get_cache_folder()
        is_cache = Path(folder) == cache_folder

        try:
            if is_cache:
                cache_folder.mkdir(parents=True, exist_ok=True)  # created on first extraction, may not exist yet

            output_file = self.query_exec.output_file
            if is_cache and output_file and output_file.exists():
                utils.showfile(output_file)
            else:
                utils.showfile(folder)
        except (OSError, ValueError) as e:
            log(f"Couldn't open {folder}: {e}", logging.WARNING)
            error = file_error(e) if isinstance(e, OSError) else e
            msg = _("Unable to open:\n{folder}\n\n{error}").format(folder=folder, error=translated_msg(error))
            messagebox.showerror(_("Opening the folder"), msg, parent=self)

    def orphan_queries(self) -> None:
        orphans = orphan_queries(self.app_ctx, self.user_ctx, self.app_ctx.settings.queries_folder)
        if not orphans:
            self.output_msg(_("No orphan query!"))
        else:
            self.output_msg(_("List of the orphan queries:") + "\n")
            for orphan in orphans:
                self.output_msg(f"{orphan.name}\n", "end")

    # ------------------------------------------------------------------------------------------
    # Output area
    # ------------------------------------------------------------------------------------------
    def output_msg(self, txt_message: str, start_pos: str = "1.0", end_pos: str = "end", tag: str = "") -> None:
        try:  # fails at startup while the widget doesn't exist yet
            self.output_textbox["state"] = "normal"

            if not tag:
                self.output_textbox.replace(start_pos, end_pos, txt_message)
            else:
                self.output_textbox.insert(start_pos, txt_message, tag)

            self.output_textbox.see(tk.END)
            self.output_textbox["state"] = "disabled"
        except AttributeError:
            pass

    def output_tab_aligned(self, txt_message: str) -> None:
        """Writes `txt_message` in place of the output, the text after the first tab of each line in a column just
        past the widest text before it"""
        aligned_tag = "aligned"

        text_font = font.Font(font=self.output_textbox["font"])
        widths = [text_font.measure(line.partition("\t")[0]) for line in txt_message.splitlines() if "\t" in line]

        tab_stop = max(widths, default=0) + text_font.measure(" ")
        self.output_textbox.tag_configure(aligned_tag, tabs=(tab_stop,))

        self.output_msg("")
        self.output_msg(txt_message, tag=aligned_tag)

    def output_is_empty(self) -> bool:
        return not self.output_textbox.get("1.0", "end-1c")

    def output_at_line_start(self) -> bool:
        return self.output_textbox.index("end-1c").split(".")[1] == "0"

    def output_has_tag(self, tag: str) -> bool:
        return bool(self.output_textbox.tag_ranges(tag))

    # ------------------------------------------------------------------------------------------
    # Queries list: filter and selection
    # ------------------------------------------------------------------------------------------
    def update_window_title(self) -> None:
        selected_server: str = self.servers_cb.get()  # empty string if none
        if selected_server:
            self.title(self.get_default_title() + " | " + selected_server)

    def queries_filter_focus(self) -> None:
        self.queries_disable_filter = True
        self.queries_entry_filter.focus()

    def queries_filter(self, text_filter: str = "") -> None:
        # return early if text_filter did not change since last call
        try:
            if self.queries_disable_filter and text_filter == self.queries_previous_filter:
                return
        except AttributeError:
            self.queries_disable_filter: bool
            self.queries_previous_filter: str

        self.queries_disable_filter = False
        self.queries_previous_filter = text_filter

        # reset display and state before rebuilding queries list
        for item in self.queries_tree.get_children():
            self.queries_tree.delete(item)

        self.params_frame.clear()
        self.query = None
        self.output_msg("")
        self.update_window_title()

        # retrieve current selected server
        cb_current = self.servers_cb.current()
        self.server_id = list(self.servers_dict.keys())[cb_current] if cb_current > -1 else ""
        server = self.servers_dict.get(self.server_id, None)

        # retrieve queries depending on whether server is local, remote cached or not
        if server is None:
            self.queries = []
        elif isinstance(server, Server):
            self.queries = filter_queries(
                self.app_ctx.servers, self.queries_all_local, self.server_id, self.user_ctx.user
            )
        elif self.server_id in self.queries_by_remote_server:
            self.queries = self.queries_by_remote_server[self.server_id]
        else:
            self.refresh_queries(remote_server=server)
            return  # remote not cached, refresh_queries() will callback filter after fetching queries

        # display queries matching text_filter
        self.queries_tree.tag_configure("hidden", foreground="gray")
        for item in self.queries:
            if (
                text_filter == ""
                or item.name.lower().find(text_filter.lower()) != -1
                or item.description.lower().find(text_filter.lower()) != -1
            ):
                color = "none" if item.description[0:3] != "(*)" else "hidden"
                self.queries_tree.insert("", tk.END, values=(item.name, item.description), iid=id(item), tags=color)

    def tree_autosize(self) -> None:
        cols_to_autosize = (0,)  # first column only
        ui_utils.tree_autosize(self.queries_tree, columns=cols_to_autosize)

    def tree_selection_change(self, _: tkEvent) -> None:
        selected_iid = self.queries_tree.focus()
        selected_values = self.queries_tree.item(selected_iid, "values")

        self.output_msg("")

        if selected_values == "":
            self.menu_query.entryconfig(self.menu_execute_idx, state="disable")
            self.menu_query.entryconfig(self.menu_debug_idx, state="disable")
            self.btn_execute["state"] = "disable"
            self.btn_debug["state"] = "disable"
            self.params_frame.show(query=None)
        else:
            self.menu_query.entryconfig(self.menu_execute_idx, state="normal")
            self.menu_query.entryconfig(self.menu_debug_idx, state="normal")
            self.btn_execute["state"] = "enable"
            self.btn_debug["state"] = "enable"
            for query in self.queries:
                if selected_iid == str(id(query)):
                    self.query = query
                    self.params_frame.show(query=query, query_name=selected_values[0])
                    break

    # ------------------------------------------------------------------------------------------
    # Child windows
    # ------------------------------------------------------------------------------------------
    def open_logs(self, all: bool = False) -> None:
        if not all and self.query is not None:
            LogsWindow(self.user_ctx.user_logs, self.user_ctx.user_prefs, parent=self, query_name=self.query.name)
        else:
            LogsWindow(self.user_ctx.user_logs, self.user_ctx.user_prefs, parent=self)

    def debug_query(self) -> None:
        if self.query is not None:
            DebugWindow(self.query, parent=self)

    def manage_users(self) -> None:
        if getattr(self, "user_window", None) is None or not self.user_window.winfo_exists():
            self.user_window = UsersWindow(self.app_ctx.users, parent=self)
        else:
            self.user_window.focus_set()

    def manage_servers(self) -> None:
        modified = ServersWindow.show(self.app_ctx.servers, parent=self)
        if modified:
            self.refresh_queries(reload_servers=True, hide_end_msg=True)

    def manage_remotes(self) -> None:
        modified = RemotesWindow.show(self.user_ctx.remotes, parent=self)
        if modified:
            self.refresh_queries(reload_remotes=True, hide_end_msg=True)

    def manage_user_prefs(self) -> None:
        UserPrefsWindow(
            self.user_ctx.user_prefs, parent=self, on_close_callback=self.csv_picker.refresh, on_restart=self.restart
        )

    def manage_settings(self) -> None:
        SettingsWindow(self.app_ctx.settings, parent=self, on_close_callback=self.app_ctx.settings.reload)

    def manage_password(self) -> None:
        PasswordWindow(self.app_ctx.kee, parent=self)

    def console(self) -> None:
        self.console_app.deiconify()

    def about_info(self) -> None:
        AboutWindow(parent=self, user_prefs=self.user_ctx.user_prefs, update_policy=self.app_updater.policy)


def app_start(mode: AppMode | None = None) -> None:
    i18n.activate_language(Language.SYSTEM)  # the texts shown before the preferences can be read
    try:
        prepare_user_folders()  # before any user file is opened
    except UserFolderError as e:
        log(f"{e}", logging.WARNING)
        msg = _(
            "The folder of the user's data couldn't be prepared:\n{error}"
            "\n\nYour data stays in {folder} for this session. The move will be tried again at the next start:"
            " check that no other window of {app} is open and that you can write in these folders."
        )
        show_msg_alone(
            msg.format(error=translated_msg(e), folder=get_config_folder(), app=APP_NAME), messagebox.showwarning
        )

    i18n.activate_language(UserPrefs.get_language_from_file())  # before loading any prefs so this language is used

    mode = mode or detect_client_mode()
    if mode == AppMode.HYBRID and not secret_key_available():
        show_msg_alone(
            _(
                "The hybrid mode is not available. Use a version built with the key of your installation to use it."
                "\nYou can also start the application from a folder without Pytre.db to use it as a pure client."
            )
        )
        return

    cleanup_previous_update()

    pending_update: Path | None = None
    restart = False
    try:
        my_app = App(mode)
        my_app.mainloop()
        pending_update = my_app.app_updater.pending
        restart = my_app.app_updater.restart_after or my_app.restart_after_exit
    except SystemExit:
        pass

    if Updater.is_updatable() and pending_update:  # never rename the running executable outside a real updatable build
        install_update(pending_update, restart)  # starts the new version if a restart was asked
    elif restart:
        start_new_instance()


def start_new_instance() -> None:
    """Starts the client again: its executable once built, `python -m Pytre_Client` from the sources"""
    try:
        if getattr(sys, "frozen", False):
            Updater.restart(Updater.current_exe())
        else:
            subprocess.Popen([sys.executable, "-m", "Pytre_Client"], close_fds=True)
    except OSError as e:
        log(f"Restart failed: {e}", logging.ERROR)
        msg = _("{app} couldn't be restarted automatically:\n{error}\n\nPlease start the application again yourself.")
        show_msg_alone(msg.format(app=APP_NAME, error=translated_msg(file_error(e))))


if __name__ == "__main__":
    app_start()
