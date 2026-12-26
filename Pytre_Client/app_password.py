import tkinter as tk
from tkinter import Event, messagebox, ttk

import Pytre_Client.ui_utils as ui_utils
from Pytre_Client.app_theme import set_theme
from Pytre_Core.about import APP_NAME
from Pytre_Core.i18n import _, translated_msg
from Pytre_Core.kee import Kee


class PasswordWindow(tk.Toplevel):
    def __init__(self, kee: Kee, parent: tk.Toplevel | None = None):
        super().__init__()

        self.parent: tk.Toplevel | None = parent
        if not self.parent:
            assert isinstance(self.master, tk.Tk)
            self.master.withdraw()
        else:
            self.focus_set()
            ui_utils.ui_disable_parent(self, self.parent)
            self.transient(self.parent)

        self.kee: Kee = kee
        self.kee.open_db(True)

        set_theme(self)
        self._setup_ui()
        self._events_binds()

    def _setup_ui(self):
        self.title(f"{APP_NAME} - {_('Master key')}")
        self.minsize(width=400, height=25)
        if self.parent:
            self.geometry(f"+{self.parent.winfo_x() + 200}+{self.parent.winfo_y() + 150}")
        else:
            ui_utils.ui_center(self)
        self.resizable(True, False)

        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)

        self.input_frame = ttk.Frame(self, padding=1, borderwidth=2)
        self.buttons_frame = ttk.Frame(self, padding=1, borderwidth=2)

        self.input_frame.grid(row=0, column=0, padx=4, pady=2, sticky="nswe")
        self.buttons_frame.grid(row=1, column=0, padx=4, pady=2, sticky="nswe")

        self._setup_input()
        self._setup_buttons()

    def _setup_input(self):
        self.input_frame.columnconfigure(1, weight=1)
        self.input_frame.rowconfigure(1, weight=1)

        label = ttk.Label(self.input_frame, text=_("Password:"))
        self.tk_var_pwd = tk.StringVar(value=self.kee.password)
        self.entry = ttk.Entry(self.input_frame, textvariable=self.tk_var_pwd)
        self.entry.icursor(tk.END)

        self.reveal = ttk.Button(self.input_frame, width=8)
        self.reveal.config(command=self.toggle_password)
        self.toggle_password()

        label.grid(row=0, column=0, padx=2, pady=2, sticky="nswe")
        self.entry.grid(row=0, column=1, padx=2, pady=2, sticky="nswe")
        self.reveal.grid(row=0, column=3, padx=2, pady=2, sticky="nswe")

        self.entry.focus_set()

    def _setup_buttons(self):
        self.buttons_frame.columnconfigure(0, weight=1)

        self.btn_modify = ttk.Button(self.buttons_frame, text=_("Edit"), command=self.set_change_pwd)
        self.btn_cancel = ttk.Button(self.buttons_frame, text=_("Cancel"), command=self.close)

        self.btn_modify.grid(row=0, column=0, padx=2, pady=2, sticky="nse")
        self.btn_cancel.grid(row=0, column=1, padx=2, pady=2, sticky="nse")

    def _events_binds(self):
        self.entry.bind("<Return>", lambda _: self.set_change_pwd())
        self.protocol("WM_DELETE_WINDOW", self.close)  # closing the window goes through close()

    def toggle_password(self, hide_char: str = "\U000025cf"):
        ui_utils.toggle_password(self.reveal, self.entry, hide_char)
        self.entry.focus_set()

    def set_change_pwd(self):
        new_pwd = self.tk_var_pwd.get()

        if not new_pwd:
            messagebox.showerror(_("Password"), _("The password can't be empty."), parent=self)
            return

        try:
            self.kee.pwd_change(new_pwd)
        except RuntimeError as e:
            msg = _("Changing the password failed:\n{error}").format(error=translated_msg(e))
            messagebox.showerror(_("Password"), msg, parent=self)
            return

        self.close()

    def close(self, _: Event | None = None):
        if self.parent:
            ui_utils.ui_undisable_parent(self, self.parent)
            self.parent.focus_set()
            self.destroy()  # only after the focus is given back to the parent
        else:
            self.destroy()
            self.quit()


if __name__ == "__main__":
    kee = Kee()
    my_app = PasswordWindow(kee)
    my_app.mainloop()
