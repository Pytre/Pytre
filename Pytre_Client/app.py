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
from Pytre_Client.ui_utils import show_msg_alone
from Pytre_Client.ui_utils_thread import tk_call_when_ready
from Pytre_Client.ui_window_state import RememberedWindow
from Pytre_Core import i18n, utils
from Pytre_Core.about import APP_NAME, AppImage, AppVersion
from Pytre_Core.app_folders import UserFolderError, get_cache_folder, get_config_folder, prepare_user_folders
from Pytre_Core.context import AppContext, AppMode, UserContext, detect_client_mode
from Pytre_Core.credentials import secret_key_available
from Pytre_Core.i18n import Language
from Pytre_Core.logs_central import ClientDriven as CentralLogs
from Pytre_Core.old_files import delete_files, list_old_files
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
        self.ensure_admin_exists()  # on hybrid mode create an admin if none exists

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
        messagebox.showerror(title="Erreur inattendue", message=str(exc))

    def check_database_access(self, max_attempts=5) -> None:
        if not self.app_ctx.acts_as_server:
            return

        kee = self.app_ctx.servers.kee
        if not kee.is_ko:
            return

        remaining = max_attempts
        title = "Mot de passe"
        for _ in range(max_attempts):
            pwd = InputDialog.ask(title, "Accès aux paramètres impossible !\nMot de passe :", is_pwd=True)

            # si aucun mot de passe saisi, on quitte
            if not pwd:
                messagebox.showerror(title, "Aucun mot de passe saisie.\nFermeture de l'application.")
                break
            # si réussite ouverture de la base, on sort
            if kee.pwd_try(pwd):
                messagebox.showinfo(title, "Accès restauré.\nL'application va fermer, merci de la réouvrir.")
                break

            # si échéc l'utilisateur peut réessayer jusqu'à épuisement des essais
            remaining -= 1
            msg_singular = "Mot de passe invalide !\n1 essai restant."
            msg_plural = f"Mot de passe invalide !\n{remaining} essais restants."
            if remaining > 0:
                msg = msg_singular if remaining == 1 else msg_plural
                messagebox.showerror(title=title, message=msg)
            else:
                messagebox.showerror(title, "Ouverture impossible des paramètres.\nFermeture de l'application.")

        self.app_exit()
        raise SystemExit

    def ensure_admin_exists(self) -> None:
        if self.app_ctx.acts_as_server and not self.app_ctx.users.users_admin_exists():
            msg = (
                "Aucun administrateur n'existe !\n"
                + "Vous allez être ajouté en tant qu'administrateur par défaut.\n"
                + "Pensez à mettre à jour le mot de passe et les utilisateurs après."
            )
            messagebox.showinfo(title="Base créée", message=msg)

            self.user_ctx.user.admin = True

            try:
                self.user_ctx.user.save()
            except OSError as e:
                self.user_ctx.user.admin = False
                messagebox.showerror(title="Base créée", message=f"Echec de l'ajout de l'administrateur :\n{e}")

    def check_user_access(self) -> None:
        if not self.user_ctx.user.is_authorized:
            messagebox.showerror(
                "Erreur",
                "Vous n'êtes pas dans liste des utilisateurs autorisées !"
                + "\nDonnées d'identification :"
                + f"\n- User : {self.user_ctx.user.username}",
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
                "Répertoire inexistant",
                f"Répertoire des requêtes non trouvée :\n{queries_folder}",
                parent=self,
            )
            if not self.user_ctx.user.admin:
                self.app_exit()
                raise SystemExit
            return

        # récupération version minimum exigée pour l'application et les settings
        try:
            min_app, min_settings, retrieve_failed = self.app_ctx.settings.get_min_version(queries_folder)
        except ValueError as e:
            messagebox.showerror("Erreur", f"Erreur récupération versions mini : {e}", parent=self)
            if not self.user_ctx.user.admin:
                self.app_exit()
                raise SystemExit from None
            return

        # vérification version settings
        if not self.app_ctx.settings.ctrl_version(self.app_ctx.settings.settings_version, min_settings):
            messagebox.showerror(
                "Version settings.db",
                "Le fichier settings.db utilisé n'est pas à jour :"
                f"\n  - Version utilisée : {self.app_ctx.settings.settings_version}"
                f"\n  - Version mini : {min_settings}"
                "\n\nMerci d'utiliser le fichier des settings à jour",
                parent=self,
            )
            if not self.user_ctx.user.admin:
                self.app_exit()
                raise SystemExit

        # vérification version application
        current_version = AppVersion.current()
        if not self.app_ctx.settings.ctrl_version(current_version.base_version, min_app):
            messagebox.showerror(
                f"Version {APP_NAME}",
                f"Votre version de {APP_NAME} n'est pas à jour :"
                f"\n  - Version utilisée : {current_version.base_version}"
                f"\n  - Version mini : {min_app}"
                "\n\nMerci d'utiliser une version à jour",
                parent=self,
            )
            if not self.user_ctx.user.admin:
                self.app_exit()
                raise SystemExit

        # alerter si version mini requises mais non trouvées
        if retrieve_failed:
            messagebox.showerror(
                "Erreur récupération versions mini",
                "Problème lors de la récupération des infos de version mini requises :"
                f"\n  - Version mini app : {min_app}"
                f"\n  - Version mini paramètres : {min_settings}",
                parent=self,
            )

    def cache_folder_cleanup(self) -> None:
        cache_folder = get_cache_folder()
        cache_number_of_days = self.user_ctx.user_prefs.get(PrefEnum.CACHE_DAYS)

        files = list_old_files(cache_folder, age_in_days=cache_number_of_days)
        if files:
            delete_files(files)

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
        self.menu_query.add_command(label="Executer", state="disabled", command=self.execute_query)
        self.menu_query.add_command(
            label="Recharger", command=lambda: self.refresh_queries(reload_servers=True, reload_remotes=True)
        )
        self.menu_query.add_separator()
        self.menu_query.add_command(label="Journal...", command=lambda: self.open_logs(True))
        self.menu_query.add_command(label="Debug...", state="disabled", command=self.debug_query)
        self.menu_query.add_separator()
        self.menu_query.add_command(
            label="Dossier cache...",
            command=lambda: self.open_folder(get_cache_folder()),
        )
        self.menu_query.add_separator()
        self.menu_query.add_command(label="Quitter", command=self.app_exit)
        menubar.add_cascade(label="Requêtes", menu=self.menu_query)

        # user settings menu
        menu_prefs = tk.Menu(menubar, tearoff=False)
        menu_prefs.add_command(label="Remotes...", command=self.manage_remotes)
        menu_prefs.add_command(label="Paramètres utilisateur...", command=self.manage_user_prefs)
        menu_prefs.add_separator()
        self.remember_window_var = tk.BooleanVar(value=self.remembered_window.enabled)
        menu_prefs.add_checkbutton(
            label="Mémoriser la taille et la position",
            variable=self.remember_window_var,
            command=self.toggle_remember_window,
        )
        menubar.add_cascade(label="Préférences", menu=menu_prefs)

        # admin menu
        menu_admin = None
        if self.app_ctx.acts_as_server and self.user_ctx.user.admin:
            menu_admin = tk.Menu(menubar, tearoff=False)
            menu_admin.add_command(label="Utilisateurs...", command=self.manage_users)
            menu_admin.add_command(label="Serveurs...", command=self.manage_servers)
            menu_admin.add_separator()
            menu_admin.add_command(label="Paramètres généraux...", command=self.manage_settings)
            menu_admin.add_command(label="Paramètres, mot de passe...", command=self.manage_password)
            menu_admin.add_separator()

            self.menu_admin_queries = tk.Menu(menubar, tearoff=False)
            self.menu_admin_queries.add_command(
                label="Dossier...",
                command=lambda: self.open_folder(self.app_ctx.settings.queries_folder),
            )
            self.menu_admin_queries.add_command(label="Liste orphelines", command=self.orphan_queries)

            menubar.add_cascade(label="Administration", menu=menu_admin)
            menu_admin.add_cascade(label="Requêtes", menu=self.menu_admin_queries)

        # about menu
        menu_about = tk.Menu(menubar, tearoff=False)
        menu_about.add_command(label="Ouvrir la console...", command=self.console)
        menu_about.add_separator()
        if self.app_updater.can_update:
            menu_about.add_command(label="Recherche de mise à jour...", command=self.app_updater.check_manually)
        menu_about.add_command(label=f"À propos de {APP_NAME}...", command=self.about_info)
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

        self.servers_label = ttk.Label(self.left_frame, text="Serveur :", justify=tk.LEFT)
        self.servers_cb = ttk.Combobox(self.left_frame, width=20, state="readonly")

        self.queries_filter_text = tk.StringVar()
        self.queries_label_filter = ttk.Label(self.left_frame, text="Filtre :", justify=tk.LEFT)
        self.queries_entry_filter = ttk.Entry(self.left_frame, textvariable=self.queries_filter_text, width=25)
        self.queries_btn_refresh = ttk.Button(
            self.left_frame,
            text="\U00002b6e",
            width=4,
            command=lambda: self.refresh_queries(reload_servers=True, reload_remotes=True),
        )

        self.queries_tree = ttk.Treeview(self.left_frame, columns=(1, 2), show="headings", selectmode="browse")
        self.queries_tree.heading(1, text="Code")
        self.queries_tree.heading(2, text="Description")
        self.queries_tree.column(1, width=100, stretch=False)
        self.queries_tree.column(2, width=250, stretch=True)

        self.queries_tree_scrollbar_y = ttk.Scrollbar(
            self.left_frame, orient="vertical", command=self.queries_tree.yview
        )
        self.queries_tree["yscrollcommand"] = self.queries_tree_scrollbar_y.set

        # placement des éléments dans la frame
        self.servers_label.grid(row=0, column=0, padx=2, pady=2, sticky="nswe")
        self.servers_cb.grid(row=0, column=1, padx=2, pady=2, sticky="nswe")
        self.queries_label_filter.grid(row=0, column=2, padx=2, pady=2, sticky="nswe")
        self.queries_entry_filter.grid(row=0, column=3, columnspan=3, padx=2, pady=2, sticky="nswe")
        self.queries_btn_refresh.grid(row=0, column=6, columnspan=2, padx=2, pady=2, sticky="nswe")
        self.queries_tree.grid(row=1, column=0, columnspan=8, padx=2, pady=2, sticky="nswe")
        self.queries_tree_scrollbar_y.grid(row=1, column=7, sticky="nse")

        # paramètrage poids lignes et colonnes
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
        self.output_label = ttk.Label(self.output_frame, text="Messages / Fenêtre d'execution", style=self.s_header)
        self.output_frame.config(labelwidget=self.output_label)

        self.output_frame.grid(row=0, column=0, padx=0, pady=0, sticky="nswe")

        self.output_textbox = tk.Text(
            self.output_frame,
            width=75,
            height=7,
            wrap="word",
            state="disabled",
            font=("TkFixedFont", self.font_size),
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

        self.btn_log = ttk.Button(self.btn_frame, text="\U0001f56e", width=4, command=self.open_logs)
        self.btn_execute = ttk.Button(self.btn_frame, text="Executer", state="disable", command=self.execute_query)
        self.btn_debug = ttk.Button(self.btn_frame, text="Debug", state="disable", command=self.debug_query)

        self.btn_log.grid(row=0, column=0, padx=2, pady=0, sticky="nswe")
        self.btn_execute.grid(row=0, column=2, padx=2, pady=0, sticky="nswe")
        self.btn_debug.grid(row=0, column=3, padx=2, pady=0, sticky="nswe")

        # paramètrage des poids des lignes et colonnes
        self.btn_frame.rowconfigure(0, weight=1)
        for column in range(self.btn_frame.grid_size()[0]):
            my_weight = 1 if column == 1 else 0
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
        self.protocol("WM_DELETE_WINDOW", self.app_exit)  # arrêter le programme quand fermeture de la fenêtre

    # ------------------------------------------------------------------------------------------
    # Lock / Unlock UI
    # ------------------------------------------------------------------------------------------
    def lock_ui(self, query_exec: bool = False) -> None:
        if query_exec:
            self.menu_query.entryconfig("Executer", label="Interrompre")
            self.btn_execute["text"] = "Interrompre"

        self.menu_query.entryconfig("Recharger", state="disable")

        if self.user_ctx.user.admin:
            self.menu_admin_queries.entryconfig("Liste orphelines", state="disable")

        self.servers_cb["state"] = "disable"
        self.queries_entry_filter["state"] = "disable"
        self.queries_btn_refresh["state"] = "disable"
        self.queries_tree["selectmode"] = "none"
        self.params_frame.set_enabled(False)

    def unlock_ui(self, query_exec: bool = False) -> None:
        if query_exec:
            self.menu_query.entryconfig("Interrompre", label="Executer")
            self.btn_execute["text"] = "Executer"

        self.menu_query.entryconfig("Recharger", state="normal")

        if self.user_ctx.user.admin:
            self.menu_admin_queries.entryconfig("Liste orphelines", state="normal")

        self.servers_cb["state"] = "readonly"
        self.queries_entry_filter["state"] = "enable"
        self.queries_btn_refresh["state"] = "enable"
        self.queries_tree["selectmode"] = "browse"
        self.params_frame.set_enabled(True)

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

        overlay = MsgOverlay.display(self, "Chargement des requêtes...", 1500)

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
            self.output_msg("Aucune remote, ajouter en une : Préférences -> Remotes...\n", "end")

        self.after_idle(lambda: self._ask_for_remote_logins(on_end=self.app_updater.check_at_startup))

    def _queries_load_show_errors(
        self, local_load: QueriesLoad | None, remote_load: RemoteQueriesLoad | None, reload_remotes: bool
    ) -> None:
        """Writes in the output what went wrong: the queries not loaded, the remotes unable to give their servers
        when reloaded, the remote server unable to answer"""
        errors_msg = (local_load.errors if local_load else []) + (remote_load.errors if remote_load else [])

        if reload_remotes:
            errors_msg += [str(r.last_error) for r in self.user_ctx.remotes.remotes_dict.values() if r.last_error]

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
                messagebox.showerror("Rechargement", remote_load.remote_error_msg, parent=self)
        elif not at_startup and not first_remote_load:
            messagebox.showinfo("Rechargement", "Ok requêtes rechargées", parent=self)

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
        header = "1 remote demande" if len(remotes) == 1 else f"{len(remotes)} remotes demandent"
        buttons = ("Se connecter", "Ignorer", "Ne plus demander")
        answer = MsgDialog.ask("Connexion aux remotes", f"{header} une connexion :\n{names}", buttons, parent=self)

        if answer == buttons[0]:
            self._run_remote_logins(remotes, on_end)
            return

        if answer == buttons[2]:
            for r in remotes:
                r.address.ask_for_login = False
            self.user_ctx.remotes.save_remotes()
            self.output_msg("Connexion au démarrage désactivée, réactivable dans Préférences -> Remotes...\n", "end")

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
                name += f" (r : {v.address.description_for_ui})"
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
            messagebox.showwarning("Warning", "Aucune requête de sélectionnée !", parent=self)
            return

        if self.query_exec.is_running:  # if a query is already running stop it
            self.query_exec.request_stop()
            return

        self.output_msg("")
        if self.params_frame.read_values():
            self.query_exec.start(self.server_id, self.query)
        else:
            self.output_msg("Impossible d'executer, tant que des paramètres ne sont pas valides :\n", "1.0", "1.0")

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
            msg = "Une exécution est en cours : la langue s'appliquera au prochain démarrage."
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
            msg = f"Echec ouverture de :\n{folder}\n\n{e}"
            messagebox.showerror("Ouverture du dossier", msg, parent=self)

    def orphan_queries(self) -> None:
        orphans = orphan_queries(self.app_ctx, self.user_ctx, self.app_ctx.settings.queries_folder)
        if not orphans:
            self.output_msg("Aucune requête orpheline !")
        else:
            self.output_msg("Liste des requêtes orphelines :\n")
            for orphan in orphans:
                self.output_msg(f"{orphan.name}\n", "end")

    # ------------------------------------------------------------------------------------------
    # Output area
    # ------------------------------------------------------------------------------------------
    def output_msg(self, txt_message: str, start_pos: str = "1.0", end_pos: str = "end", tag: str = "") -> None:
        try:  # erreur à l'initialisation quand le ctrl n'existe pas encore
            self.output_textbox["state"] = "normal"

            if not tag:
                self.output_textbox.replace(start_pos, end_pos, txt_message)
            else:
                self.output_textbox.insert(start_pos, txt_message, tag)

            self.output_textbox.see(tk.END)
            self.output_textbox["state"] = "disabled"
        except AttributeError:
            pass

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
        cols_to_autosize = (0,)  # uniquement première colonne
        ui_utils.tree_autosize(self.queries_tree, columns=cols_to_autosize)

    def tree_selection_change(self, _: tkEvent) -> None:
        selected_iid = self.queries_tree.focus()
        selected_values = self.queries_tree.item(selected_iid, "values")

        self.output_msg("")

        if selected_values == "":
            self.menu_query.entryconfig("Executer", state="disable")
            self.menu_query.entryconfig("Debug...", state="disable")
            self.btn_execute["state"] = "disable"
            self.btn_debug["state"] = "disable"
            self.params_frame.show(query=None)
        else:
            self.menu_query.entryconfig("Executer", state="normal")
            self.menu_query.entryconfig("Debug...", state="normal")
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
        UserPrefsWindow(self.user_ctx.user_prefs, parent=self, on_restart=self.restart)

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
        show_msg_alone(
            f"Le dossier des données utilisateur n'a pas pu être préparé :\n{e}"
            f"\n\nVos données restent dans {get_config_folder()} pour cette session. Le déplacement sera"
            f" retenté au prochain démarrage : vérifiez qu'aucune autre fenêtre de {APP_NAME} n'est ouverte"
            " et que vous avez les droits d'écriture sur ces dossiers.",
            messagebox.showwarning,
        )

    i18n.activate_language(UserPrefs.get_language_from_file())  # before loading any prefs so this language is used

    mode = mode or detect_client_mode()
    if mode == AppMode.HYBRID and not secret_key_available():
        show_msg_alone(
            "Le mode hybride n'est pas disponible. Utilisez une version compilée avec la clé de votre"
            " installation pour pouvoir l'utiliser."
            "\nVous pouvez aussi lancer l'application depuis un dossier sans Pytre.db pour vous en servir"
            " en tant que client pur.",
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
        show_msg_alone(
            f"{APP_NAME} n'a pas pu être relancé automatiquement :\n{e}\n\nMerci de relancer vous-même l'application."
        )


if __name__ == "__main__":
    app_start()
