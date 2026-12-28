"""Choice of the csv preset from the main window: the interface of Pytre_Core/csv_prefs.py there"""

import tkinter as tk
from tkinter import ttk
from typing import Protocol

from Pytre_Core.csv_prefs import CsvPrefs, CsvPreset
from Pytre_Core.i18n import Language, _
from Pytre_Core.user_prefs import PrefEnum, UserPrefs


class PickerOutput(Protocol):
    """The output area of the main window, as the picker writes the values of the preset chosen in it"""

    def output_tab_aligned(self, txt_message: str) -> None: ...


class CsvPresetPicker(ttk.Frame):
    """A button showing the code of the csv preset in use, a click on it showing or hiding beside the list of the
    presets, as the user left it at the last start. A preset chosen in the list is saved at once and used from the
    next execution."""

    def __init__(self, parent: tk.Misc, user_prefs: UserPrefs, output: PickerOutput) -> None:
        super().__init__(parent)

        self._user_prefs: UserPrefs = user_prefs
        self._output: PickerOutput = output
        self._presets: list[CsvPreset | Language] = []  # in the order of the list's values

        self._setup_ui()
        self._setup_events_binds()

        self.refresh()
        self._show_presets(user_prefs.get(PrefEnum.CSV_PRESETS_SHOWN))

    # ------------------------------------------------------------------------------------------
    # UI setup
    # ------------------------------------------------------------------------------------------
    def _setup_ui(self) -> None:
        self._toggle_button = ttk.Button(self, text="Csv", width=5, command=self.toggle)
        self.presets_label = ttk.Label(self, text=_("CSV format:") + " ", state="readonly")
        self._presets_cb = ttk.Combobox(self, state="readonly")

        self._toggle_button.grid(row=0, column=0, padx=0, pady=0, sticky="nswe")
        self.presets_label.grid(row=0, column=1, padx=2, pady=0, sticky="nswe")
        self._presets_cb.grid(row=0, column=2, padx=(2, 0), pady=(2, 0), sticky="nswe")

        self.rowconfigure(0, weight=1)
        self.columnconfigure(2, weight=1)

    def _setup_events_binds(self) -> None:
        self._presets_cb.bind("<<ComboboxSelected>>", lambda _: self._preset_selected())
        self._presets_cb.bind("<FocusOut>", lambda _: self._presets_cb.selection_clear())

    # ------------------------------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------------------------------
    def toggle(self) -> None:
        """Shows the list of the presets if hidden, hides it otherwise, and remembers it for the next start"""
        shown = not self._user_prefs.get(PrefEnum.CSV_PRESETS_SHOWN)
        self._user_prefs.set(PrefEnum.CSV_PRESETS_SHOWN, shown)
        self._show_presets(shown)

    def refresh(self) -> None:
        """Shows the presets as the preferences order them, the one in use selected and its code on the button"""
        csv_prefs: CsvPrefs = self._user_prefs.get(PrefEnum.CSV_PREFS)
        self._presets = csv_prefs.ordered_presets_list()
        labels = [CsvPrefs.label_of(preset) for preset in self._presets]

        self._presets_cb["values"] = labels
        self._presets_cb["width"] = max(len(label) for label in labels)
        self._presets_cb.current(self._presets.index(csv_prefs.preset))
        self._toggle_button["text"] = CsvPrefs.code_of(csv_prefs.preset)

    def set_enabled(self, enabled: bool) -> None:
        """Greys the list during an execution, the button staying usable"""
        self._presets_cb["state"] = "readonly" if enabled else "disabled"

    # ------------------------------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------------------------------
    def _show_presets(self, shown: bool) -> None:
        if shown:
            self.presets_label.grid()
            self._presets_cb.grid()
        else:
            self.presets_label.grid_remove()
            self._presets_cb.grid_remove()

    def _preset_selected(self) -> None:
        """Saves the preset chosen, then refreshes, a language moving to the top of the recent ones, and shows its
        values"""
        csv_prefs: CsvPrefs = self._user_prefs.get(PrefEnum.CSV_PREFS)
        csv_prefs.use_preset(self._presets[self._presets_cb.current()])
        self._user_prefs.set(PrefEnum.CSV_PREFS, csv_prefs)
        self.refresh()

        header = _("CSV format of the extractions set to:")
        rows = [line.partition(":") for line in csv_prefs.format.describe().splitlines()]
        aligned_values = "\n".join(f"{label}{sep}\t {val}" if sep else label for label, sep, val in rows)
        self._output.output_tab_aligned(f"{header}\n{aligned_values}")
