import copy
import sys
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from tkinter import Event, messagebox, ttk
from typing import Any

import Pytre_Client.ui_utils as ui_utils
from Pytre_Client.app_theme import set_theme
from Pytre_Core import i18n
from Pytre_Core.about import APP_NAME
from Pytre_Core.csv_prefs import CsvPrefs, CsvPreset
from Pytre_Core.formats import CsvFormat
from Pytre_Core.i18n import Language, _, translated_msg
from Pytre_Core.settings import Settings
from Pytre_Core.user_prefs import PrefEnum, UserPrefs

CSV_PRESET_KEY: str = "csv_preset"  # entry of the csv preset, the CSV_FIELD_KEYS ones show its values
CSV_FIELD_KEYS: dict[str, str] = {  # entry -> CsvFormat field it shows
    "csv_date_format": "date_format",
    "csv_decimal_separator": "decimal_separator",
    "csv_delimiter": "delimiter",
    "csv_quotechar": "quotechar",
}
CSV_ENCODING_KEY: str = "csv_encoding"  # entry of the csv encoding, the same whatever the preset


@dataclass(frozen=True)
class SetupInfos:
    title: str
    callbacks: tuple[Callable[[], None], ...] = field(default_factory=tuple)


class EntryType(Enum):
    TEXT = "text"
    CHECKBOX = "checkbox"
    COMBOBOX = "combobox"


@dataclass(frozen=True)
class EntrySpec:
    text: str
    type: EntryType = EntryType.TEXT
    cmd: Callable[[], None] | None = None
    transform: Callable[[str | Path], str] | None = None
    choices: dict[str, str] = field(default_factory=dict)  # of a combobox: value -> label, first one is the default


@dataclass(frozen=True)
class EntryWidgets:
    w_label: ttk.Label
    w_entry: ttk.Widget
    w_var: tk.Variable
    transform: Callable[[str | Path], str] | None
    choices: dict[str, str] = field(default_factory=dict)

    def get_value(self) -> Any:
        """Value of the entry: for a combobox, the value of the choice at the position selected"""
        if self.choices:
            assert isinstance(self.w_entry, ttk.Combobox)
            position = max(self.w_entry.current(), 0)  # nothing selected: the first choice, the default
            return list(self.choices.keys())[position]
        return self.w_var.get()

    def set_value(self, value: Any) -> None:
        """Shows `value`: for a combobox, selects the choice of this value, the first one (the default) if it isn't
        one of them"""
        if self.choices:
            assert isinstance(self.w_entry, ttk.Combobox)
            values = list(self.choices.keys())
            self.w_entry.current(values.index(value) if value in values else 0)
            return
        self.w_var.set(value)


class MainSettingsWindow(tk.Toplevel):
    def __init__(self, parent=None, on_close_callback=None):
        super().__init__()
        self.parent = parent
        self.on_close_callback = on_close_callback
        if self.parent:
            self.focus_set()
            ui_utils.ui_disable_parent(self, self.parent)
            self.transient(self.parent)
        else:
            assert isinstance(self.master, tk.Tk)
            self.master.withdraw()

        self.entries: dict[str, EntryWidgets] = {}

        set_theme(self)
        self._setup_ui()
        self._events_binds()

    # ------------------------------------------------------------------------------------------
    # UI setup
    # ------------------------------------------------------------------------------------------
    def _setup_ui_infos(self) -> SetupInfos:
        """Override in subclasses: the infos setup_ui uses"""
        return SetupInfos(
            title=f"{APP_NAME} - {_('Settings')}",
            callbacks=(),
        )

    def _setup_ui(self):
        setup_infos = self._setup_ui_infos()

        self.title(setup_infos.title)

        self.minsize(width=400, height=100)
        if self.parent:
            self.geometry(f"+{self.parent.winfo_x() + 200}+{self.parent.winfo_y() + 150}")
        elif sys.platform == "win32":
            self.geometry("+200+150")
        self.resizable(True, True)

        self.entries_frame = ttk.Frame(self, padding=1, borderwidth=2)
        self.buttons_frame = ttk.Frame(self, padding=1, borderwidth=2)

        self.entries_frame.grid(row=0, column=0, padx=4, pady=4, sticky="nswe")
        self.buttons_frame.grid(row=1, column=0, padx=4, pady=4, sticky="nswe")

        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)

        self._setup_entries()
        self._setup_buttons()
        self.settings_load()

        if setup_infos.callbacks:
            for func in setup_infos.callbacks:
                func()

    def _get_entries_spec(self) -> dict[str, EntrySpec]:
        """Override in subclasses: the specs of the settings' entries"""
        return {}

    def _setup_entries(self):
        """Creates the entries of the settings in the UI"""
        self.entries_frame.columnconfigure(1, weight=1)

        specs = self._get_entries_spec()

        for num_row, (key, spec) in enumerate(specs.items()):
            w_label = ttk.Label(self.entries_frame, text=_("{description}:").format(description=spec.text) + " ")

            w_entry: ttk.Widget
            w_var: tk.Variable
            if spec.type == EntryType.CHECKBOX:
                w_var = tk.BooleanVar()
                w_entry = ttk.Checkbutton(self.entries_frame, variable=w_var, onvalue=True, offvalue=False)
                w_entry.configure(command=spec.cmd or "")
            elif spec.type == EntryType.COMBOBOX:
                w_var = tk.StringVar()
                w_entry = ttk.Combobox(self.entries_frame, textvariable=w_var, state="readonly")
                w_entry.configure(values=list(spec.choices.values()))  # the labels
                if spec.cmd:
                    w_entry.bind("<<ComboboxSelected>>", lambda _event, cmd=spec.cmd: cmd())
            else:
                w_var = tk.StringVar()
                w_entry = ttk.Entry(self.entries_frame, textvariable=w_var)

            self.entries[key] = EntryWidgets(
                w_label=w_label, w_entry=w_entry, w_var=w_var, transform=spec.transform, choices=spec.choices
            )

            w_label.grid(row=num_row, column=0, padx=2, pady=2, sticky="nswe")
            w_entry.grid(row=num_row, column=1, columnspan=2, padx=2, pady=2, sticky="nswe")

    def _setup_buttons(self):
        self.buttons_frame.columnconfigure(0, weight=1)

        self.btn_save = ttk.Button(self.buttons_frame, text=_("Save"), command=self.settings_save)
        self.btn_cancel = ttk.Button(self.buttons_frame, text=_("Cancel"), command=self.app_exit)

        self.btn_save.grid(row=0, column=1, padx=2, pady=2, sticky="nse")
        self.btn_cancel.grid(row=0, column=2, padx=2, pady=2, sticky="nse")

    # ------------------------------------------------------------------------------------------
    # Event bindings
    # ------------------------------------------------------------------------------------------
    def _events_binds(self):
        self.protocol("WM_DELETE_WINDOW", self.app_exit)  # closing the window goes through app_exit()

    # ------------------------------------------------------------------------------------------
    # Loading and saving the settings
    # ------------------------------------------------------------------------------------------
    def settings_load(self):
        """Override in subclasses: fills the entries"""
        pass

    def settings_save(self):
        """Override in subclasses: saves the values of the entries"""
        pass

    # ------------------------------------------------------------------------------------------
    # Other methods
    # ------------------------------------------------------------------------------------------
    def normalize_path(self, val: str | Path) -> str:
        return str(Path(val)) if val else ""

    def app_exit(self, _: Event | None = None):
        if self.on_close_callback:
            self.on_close_callback()

        if self.parent:
            ui_utils.ui_undisable_parent(self, self.parent)

        self.destroy()

        if self.parent is None:
            self.quit()


class SettingsWindow(MainSettingsWindow):
    def __init__(self, settings: Settings, parent=None, on_close_callback=None):
        self.settings = settings
        self.settings.reload()
        super().__init__(parent=parent, on_close_callback=on_close_callback)

    # ------------------------------------------------------------------------------------------
    # UI setup
    # ------------------------------------------------------------------------------------------
    def _setup_ui_infos(self) -> SetupInfos:
        return SetupInfos(
            title=f"{APP_NAME} - {_('General settings')}",
            callbacks=(self._set_logs_folder_state,),
        )

    def _get_entries_spec(self) -> dict[str, EntrySpec]:
        return {
            "queries_folder": EntrySpec(text=_("Queries folder"), transform=self.normalize_path),
            "logs_are_on": EntrySpec(
                text=_("Query execution logs"), type=EntryType.CHECKBOX, cmd=self._set_logs_folder_state
            ),
            "logs_folder": EntrySpec(text=_("Query Logs folder"), transform=self.normalize_path),
            "settings_version": EntrySpec(text=_("Version of the settings")),
        }

    def _set_logs_folder_state(self):
        state: bool = self.entries["logs_are_on"].w_var.get()
        folder_entry = self.entries["logs_folder"].w_entry

        assert isinstance(folder_entry, ttk.Entry)
        folder_entry["state"] = "normal" if state else "disabled"

    # ------------------------------------------------------------------------------------------
    # Loading and saving the settings
    # ------------------------------------------------------------------------------------------
    def settings_load(self):
        for key, item in self.entries.items():
            val = getattr(self.settings, key)
            if item.transform:
                val = item.transform(val)
            item.w_var.set(val)

    def settings_save(self):
        for key, item in self.entries.items():
            val = item.w_var.get()
            setattr(self.settings, key, val)

        try:
            self.settings.save()
        except (LookupError, ValueError, OSError) as e:
            messagebox.showerror(title=_("Settings update"), message=translated_msg(e), parent=self)
            return

        self.app_exit()


class UserPrefsWindow(MainSettingsWindow):
    def __init__(
        self, user_prefs: UserPrefs, parent=None, on_close_callback=None, on_restart: Callable[[], None] | None = None
    ):
        """`on_restart` restarts the app, proposed when the language changed"""
        self.user_prefs = user_prefs
        self.on_restart = on_restart
        self.language_at_open: Language = user_prefs.get(PrefEnum.LANGUAGE)

        self.csv_prefs: CsvPrefs = user_prefs.get(PrefEnum.CSV_PREFS)
        self.csv_presets: dict[str, CsvPreset | Language] = {
            preset.value: preset for preset in self.csv_prefs.ordered_presets_list()
        }
        self.csv_shown: CsvPreset | Language = self.csv_prefs.preset  # preset whose values the csv entries show
        self.csv_custom_texts: dict[str, str] = self.csv_prefs.custom.to_dict()  # Custom's, kept while another shows

        super().__init__(parent=parent, on_close_callback=on_close_callback)  # builds the entries: needs the above

    # ------------------------------------------------------------------------------------------
    # UI setup
    # ------------------------------------------------------------------------------------------
    def _setup_ui_infos(self) -> SetupInfos:
        return SetupInfos(
            title=f"{APP_NAME} - {_('User settings')}",
            callbacks=(),
        )

    def _get_entries_spec(self) -> dict[str, EntrySpec]:
        csv_choices = {preset.value: CsvPrefs.label_of(preset) for preset in self.csv_prefs.ordered_presets_list()}

        return {
            PrefEnum.LANGUAGE.json_name: EntrySpec(
                text=_("Language"), type=EntryType.COMBOBOX, choices=self._language_choices()
            ),
            CSV_PRESET_KEY: EntrySpec(
                text=_("CSV format"),
                type=EntryType.COMBOBOX,
                choices=csv_choices,
                cmd=self._csv_preset_changed,
            ),
            "csv_date_format": EntrySpec(text=_("CSV date format")),
            "csv_decimal_separator": EntrySpec(text=_("CSV decimal separator")),
            "csv_delimiter": EntrySpec(text=_("CSV field separator")),
            "csv_quotechar": EntrySpec(text=_("CSV text qualifier")),
            CSV_ENCODING_KEY: EntrySpec(text=_("CSV encoding")),
            PrefEnum.CACHE_DAYS.json_name: EntrySpec(text=_("Days of cache to keep")),
        }

    @staticmethod
    def _language_choices() -> dict[str, str]:
        """The system's language first, then the others in alphabetical order, each written in itself"""
        others = sorted(
            (language for language in Language if language is not Language.SYSTEM),
            key=lambda language: language.native_name.casefold(),
        )
        system = _("System ({language})").format(language=Language.SYSTEM.effective().native_name)
        return {Language.SYSTEM.value: system, **{language.value: language.native_name for language in others}}

    # ------------------------------------------------------------------------------------------
    # CSV format
    # ------------------------------------------------------------------------------------------
    def _csv_preset_changed(self) -> None:
        """Shows the values of the preset selected, editable for Custom only: those typed for it are kept meanwhile"""
        if self.csv_shown is CsvPreset.CUSTOM:
            self.csv_custom_texts = self._csv_get_current_values()
        self.csv_shown = self.csv_presets[self.entries[CSV_PRESET_KEY].get_value()]
        self._csv_settings_load(self.csv_shown)

    def _csv_get_current_values(self) -> dict[str, str]:
        """Values of the csv entries, by CsvFormat field"""
        return {field_name: self.entries[key].w_var.get() for key, field_name in CSV_FIELD_KEYS.items()}

    # ------------------------------------------------------------------------------------------
    # Loading the settings
    # ------------------------------------------------------------------------------------------
    def settings_load(self):
        prefs_dict = self.user_prefs.to_json()

        for key, item in self.entries.items():
            if key not in prefs_dict:
                continue

            val = prefs_dict[key]
            if item.transform:
                val = item.transform(val)
            item.set_value(val)

        self.entries[CSV_PRESET_KEY].set_value(self.csv_shown.value)
        self.entries[CSV_ENCODING_KEY].set_value(self.csv_prefs.encoding)
        self._csv_settings_load(self.csv_shown)

    def _csv_settings_load(self, preset: CsvPreset | Language) -> None:
        """Shows the values of `preset` in the csv entries, greyed but for Custom"""
        is_custom = preset is CsvPreset.CUSTOM
        format_values = self.csv_custom_texts if is_custom else self.csv_prefs.format_of(preset).to_dict()
        for key, field_name in CSV_FIELD_KEYS.items():
            item = self.entries[key]
            item.w_var.set(format_values[field_name])
            item.w_entry["state"] = "normal" if is_custom else "disabled"

    # ------------------------------------------------------------------------------------------
    # Saving the settings
    # ------------------------------------------------------------------------------------------
    def settings_save(self):
        try:
            prefs = self._entries_to_prefs()
        except KeyError as e:
            msg = _("Saving failed, key '{key}' unknown in PrefEnum").format(key=e.args[0])
            messagebox.showwarning(title=_("Settings update"), message=msg, parent=self)
            return
        except ValueError as e:
            messagebox.showerror(title=_("Settings update"), message=translated_msg(e), parent=self)
            return

        for pref_enum, val in prefs.items():
            try:
                warning = self.user_prefs.set(pref_enum, val, False)
                if warning:
                    msg = _("Warning '{key}':\n{warning}\n\nContinue?")
                    msg = msg.format(key=pref_enum.json_name, warning=warning)
                    confirm = messagebox.askyesno(title=_("Settings update"), message=msg, parent=self)
                    if not confirm:
                        return
            except (TypeError, ValueError, AttributeError) as e:
                msg = _("Saving '{key}' failed:\n{error}").format(key=pref_enum.json_name, error=translated_msg(e))
                messagebox.showerror(title=_("Settings update"), message=msg, parent=self)
                return

        if self.user_prefs.save():
            language: Language = self.user_prefs.get(PrefEnum.LANGUAGE)
            restart = False
            if language is not self.language_at_open and language.effective() is not i18n.active_language():
                msg = _("The language will apply at the next start.\nRestart now?")
                restart = self.on_restart is not None and messagebox.askyesno(
                    title=_("Language"), message=msg, parent=self
                )
            self.app_exit()
            if restart and self.on_restart is not None:
                self.on_restart()
        else:
            msg = _("Problem while saving!")
            messagebox.showerror(title=_("Settings update"), message=msg, parent=self)

    def _entries_to_prefs(self) -> dict[PrefEnum, Any]:
        """Values of the entries by preference, the csv ones gathered in the csv preferences.
        Raises KeyError if an entry isn't a preference, ValueError if the csv values aren't usable."""
        csv_keys = {CSV_PRESET_KEY, CSV_ENCODING_KEY, *CSV_FIELD_KEYS}
        prefs = {
            PrefEnum.from_json_name(key): item.get_value() for key, item in self.entries.items() if key not in csv_keys
        }
        prefs[PrefEnum.CSV_PREFS] = self._csv_prefs_to_save()
        return prefs

    def _csv_prefs_to_save(self) -> CsvPrefs:
        """The csv preferences chosen, Custom's values kept only when it's the preset chosen, the encoding whatever
        the preset. A copy: the user's preferences change only once saved. Raises ValueError if Custom's values or
        the encoding aren't usable."""
        csv_prefs = copy.deepcopy(self.csv_prefs)
        if self.csv_shown is CsvPreset.CUSTOM:
            csv_prefs.custom = CsvFormat.from_dict(self._csv_get_current_values())
        csv_prefs.encoding = self.entries[CSV_ENCODING_KEY].w_var.get()
        csv_prefs.use_preset(self.csv_shown)
        return csv_prefs


if __name__ == "__main__":
    from Pytre_Core.kee import Kee

    kee = Kee()
    settings = Settings(kee)
    settings_app = SettingsWindow(settings)

    user_prefs = UserPrefs()
    user_app = UserPrefsWindow(user_prefs)

    settings_app.mainloop()
    user_app.mainloop()
