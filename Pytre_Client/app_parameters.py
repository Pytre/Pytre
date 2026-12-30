"""Area of the main window where the parameters of the selected query are entered, each one checked as it's typed:
the interface of Pytre_Core/sql_query/parameters.py"""

import tkinter as tk
from dataclasses import dataclass
from tkinter import Event as tkEvent, ttk
from typing import Protocol, cast

from Pytre_Core.i18n import N_, _, translated_msg
from Pytre_Core.sql_query.parameters import SqlParam
from Pytre_Core.sql_query.query import Query

DEFAULT_TITLE = N_("Parameters input")
NO_PARAM_KEY = "no_param"  # key of the message shown for a query without any parameter to enter

ENTRY_MIN_CHARS: int = 15  # entries and lists never narrower: the labels wrap first
CELL_PADX: int = 2  # padding on both sides of each cell of a row
LABEL_MIN_WIDTH: int = 80  # pixels a label keeps in a very narrow area, the row overflowing then
LABEL_MARGIN: int = 10  # at least the padding and border a label adds to its wrapped text


class ParamsOutput(Protocol):
    """The output area of the main window, as the parameters area writes its checks in it"""

    def output_msg(self, txt_message: str, start_pos: str = "1.0", end_pos: str = "end", tag: str = "") -> None: ...


@dataclass(frozen=True)
class ParamRow:
    """Widgets of the row of a parameter, or only a label for the message of a query without any parameter"""

    label: ttk.Label
    entry_var: tk.StringVar | None = None
    entry: ttk.Widget | None = None
    check: ttk.Label | None = None

    def contains_widget(self, widget: tk.Misc) -> bool:
        return widget in (self.label, self.entry, self.check)

    def destroy_widgets(self) -> None:
        for widget in (self.label, self.entry, self.check):
            if widget:
                widget.destroy()


class ParamsFrame(ttk.LabelFrame):
    """Entry of the parameters of a query: one row per parameter shown, its label, its entry (text, checkbox or list)
    and a check turning green, orange (unexpected format) or red (invalid value). Scrolls when the parameters don't
    fit."""

    def __init__(self, parent: tk.Misc, output: ParamsOutput, title_style: str) -> None:
        """`output` the output area the checks are written in, `title_style` the style of the title"""
        super().__init__(parent, borderwidth=2)

        self._output: ParamsOutput = output
        self._query: Query | None = None
        self._param_rows: dict[str, ParamRow] = {}

        self._setup_ui(title_style)
        self._setup_events_binds()

    # ------------------------------------------------------------------------------------------
    # interface creation
    # ------------------------------------------------------------------------------------------
    def _setup_ui(self, title_style: str) -> None:
        self._title = ttk.Label(self, text=_(DEFAULT_TITLE), style=title_style)
        self.config(labelwidget=self._title)

        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)

        self._canvas = tk.Canvas(self, highlightthickness=0)
        self._canvas.rowconfigure(0, weight=1)
        self._canvas.columnconfigure(0, weight=1)

        self._scrollbar = ttk.Scrollbar(self, orient="vertical", command=self._canvas.yview)
        self._canvas["yscrollcommand"] = self._scrollbar.set

        self._inner = ttk.Frame(self._canvas)

        self._canvas.grid(row=0, column=0, padx=0, pady=0, sticky="nswe")
        self._scrollbar.grid(row=0, column=1, sticky="ns")
        self._windows = self._canvas.create_window((0, 0), window=self._inner, anchor="nw")

    def _setup_events_binds(self) -> None:
        self._canvas.bind("<Configure>", self._resize)
        self._canvas.bind("<Enter>", lambda _: self._canvas.bind_all("<MouseWheel>", self._scroll))
        self._canvas.bind("<Leave>", lambda _: self._canvas.unbind_all("<MouseWheel>"))

    # ------------------------------------------------------------------------------------------
    # used by the main window
    # ------------------------------------------------------------------------------------------
    def show(self, query: Query | None, query_name: str = "") -> None:
        """Updates the parameters of `query`, the query of `query_name` selected, or nothing if none is selected"""
        self.clear()
        self._query = query

        if query is None:
            self._title["text"] = _(DEFAULT_TITLE)
        else:
            self._title["text"] = _("Parameters input for {query}").format(query=query_name)
            self._show(query.parameters.params)

        self._canvas.yview_moveto(0)
        self._resize()

    def clear(self) -> None:
        """Removes the row of the parameters shown and forgets their query"""
        for param_row in self._param_rows.values():
            param_row.destroy_widgets()

        self._param_rows = {}
        self._query = None

    def read_values(self) -> bool:
        """Gives the query the values entered and checks them, every error written in the output area. Returns
        whether every value is valid."""
        if self._query is None:
            return True

        for key, param_row in self._param_rows.items():
            if param_row.entry_var is None or param_row.check is None:
                continue

            query_param = self._query.parameters.params[key]
            query_param.display_value = param_row.entry_var.get()
            try:
                self._query.update_values(key)
                if query_param.ctrl_pattern_is_ok:
                    param_row.check["background"] = "green"
                else:
                    assert query_param.ctrl_pattern
                    param_row.check["background"] = "darkorange"
                    msg = _("{description}: {value} doesn't match the expected format: {pattern}").format(
                        description=query_param.description,
                        value=param_row.entry_var.get(),
                        pattern=query_param.ctrl_pattern.pattern,
                    )
                    self._output.output_msg(msg + "\n", "end")
            except ValueError as err:
                param_row.check["background"] = "red"
                error = translated_msg(err)
                msg = _("{description}: {error}").format(description=query_param.description, error=error)
                self._output.output_msg(msg + "\n", "end")

        return self._query.values_ok()

    def set_enabled(self, enabled: bool) -> None:
        """Lock or unlock value entries"""
        for param_row in self._param_rows.values():
            entry = param_row.entry
            if entry is None:
                continue

            if not enabled:  # lock
                entry["state"] = "disable"
            else:  # unlock
                entry["state"] = "enable" if not isinstance(entry, ttk.Combobox) else "readonly"

    # ------------------------------------------------------------------------------------------
    # rows of the parameters
    # ------------------------------------------------------------------------------------------
    def _show(self, params: dict[str, SqlParam]) -> None:
        if any(p.is_shown for p in params.values()):
            self._show_with_params(params)
        else:
            self._show_with_no_param()

    def _show_with_params(self, params: dict[str, SqlParam]) -> None:
        for i, key in enumerate(params):
            if not params[key].is_shown:
                continue

            label_text = _("{description}:").format(description=params[key].description) + " "
            label = ttk.Label(self._inner, text=label_text, justify=tk.LEFT)
            if params[key].is_hidden:
                label["text"] = "(*) " + label_text
                label["foreground"] = "red"

            entry_var = tk.StringVar(name=key, value=params[key].display_value)

            entry: ttk.Widget
            if params[key].ui_control == "check":
                entry = ttk.Checkbutton(self._inner, variable=entry_var)
                entry["onvalue"] = "on"
                entry["offvalue"] = "off"
                entry_var.trace_add("write", self._on_var_write)

            elif params[key].ui_control == "list":
                widget_entry = ttk.Combobox(self._inner, textvariable=entry_var, width=ENTRY_MIN_CHARS)
                entry = widget_entry
                entry["state"] = "readonly"
                entry["values"] = tuple(params[key].authorized_values.values())
                entry_var.trace_add("write", self._on_var_write)
                entry.bind("<FocusOut>", lambda event: event.widget.selection_clear())

            else:
                entry = ttk.Entry(self._inner, textvariable=entry_var, width=ENTRY_MIN_CHARS)
                entry.bind("<FocusIn>", self._on_focus_in)
                entry.bind("<FocusOut>", self._on_input)
                entry.bind("<Return>", self._on_input)
                entry.bind("<KP_Enter>", self._on_input)

            check = ttk.Label(self._inner, text="", width=3, relief="groove", justify=tk.LEFT, background="red")

            label.grid(row=i, column=0, padx=CELL_PADX, pady=2, sticky="nswe")
            entry.grid(row=i, column=1, padx=CELL_PADX, pady=2, sticky="we")
            check.grid(row=i, column=2, padx=CELL_PADX, pady=2, sticky="we")

            self._param_rows[key] = ParamRow(label=label, entry_var=entry_var, entry=entry, check=check)

        self.read_values()  # also colours the checks

        # set rows and columns weights
        for row in range(self._inner.grid_size()[1]):
            self._inner.rowconfigure(row, weight=0)

        self._inner.columnconfigure(0, weight=0)
        self._inner.columnconfigure(1, weight=1)
        self._inner.columnconfigure(2, weight=0)

    def _show_with_no_param(self) -> None:
        label = ttk.Label(
            self._inner,
            text=_("No parameter to enter for this query"),
            font=("TkDefaultFont", 0, "bold"),
            wraplength=350,
            justify=tk.CENTER,
        )
        label.grid(row=0, column=0, columnspan=2, sticky="ns")

        self._param_rows[NO_PARAM_KEY] = ParamRow(label=label)

        self._inner.rowconfigure(0, weight=1)
        self._inner.columnconfigure(0, weight=1)

    # ------------------------------------------------------------------------------------------
    # input
    # ------------------------------------------------------------------------------------------
    def _on_focus_in(self, event: tkEvent) -> None:
        widget = event.widget

        if isinstance(widget, ttk.Entry) and not isinstance(widget, ttk.Combobox):
            widget.icursor("end")
            widget.select_range("0", "end")

    def _on_input(self, event: tkEvent) -> None:
        widget = event.widget

        if event.type == tk.EventType.FocusOut:
            widget.selection_clear()

        key = next((key for key, row in self._param_rows.items() if row.contains_widget(widget)), None)
        if key is None:  # a widget of no parameter: nothing to check
            return

        self._check_input(key)

        if event.keysym == "Return":
            self._on_focus_in(event)

    def _on_var_write(self, name, *_) -> None:
        self._check_input(name)  # the variable of a parameter is named after its key

    def _check_input(self, key: str) -> None:
        """Checks the value entered for the parameter `key`, colours its check and writes what's wrong"""
        if self._query is None:
            return

        param_row = self._param_rows[key]
        query_param = self._query.parameters.params[key]

        if param_row.entry_var:
            query_param.display_value = param_row.entry_var.get()

        try:
            self._query.update_values(key)
            color = "green"
            correct_display = query_param.display_value

            # show the value as the query reads it, e.g. a date entered in a shorter format, and correct it
            entry, entry_var = param_row.entry, param_row.entry_var
            if (
                isinstance(entry, ttk.Entry)
                and not isinstance(entry, ttk.Combobox)
                and entry_var
                and entry_var.get() != correct_display
            ):
                entry_var.set(correct_display)

            # color the check in orange when value doesn't match the expected pattern
            if not query_param.ctrl_pattern_is_ok:
                assert query_param.ctrl_pattern
                color = "darkorange"
                msg = _("{description}: {value} doesn't match the expected format: {pattern}").format(
                    description=query_param.description,
                    value=correct_display,
                    pattern=query_param.ctrl_pattern.pattern,
                )
                self._output.output_msg(msg)

        except ValueError as e:
            color = "red"
            self._output.output_msg(translated_msg(e))

        if param_row.check:
            param_row.check["background"] = color

    # ------------------------------------------------------------------------------------------
    # resizing and scrolling
    # ------------------------------------------------------------------------------------------
    def _resize(self, _: tkEvent | None = None) -> None:
        self._wrap_labels()
        self.update_idletasks()

        size_width = max(self._canvas.winfo_width(), self._inner.winfo_reqwidth())
        size_height = max(self._canvas.winfo_height(), self._inner.winfo_reqheight())
        self._canvas.itemconfig(self._windows, width=size_width, height=size_height)

        self._canvas.configure(scrollregion=self._canvas.bbox("all"))

    def _wrap_labels(self) -> None:
        """Gives the labels the width left by the entries at their minimum and the checks: a label wraps only when
        it would make the entries narrower"""
        rows = [row for key, row in self._param_rows.items() if key != NO_PARAM_KEY and row.entry and row.check]
        if not rows:
            return

        entry_width = max(cast(ttk.Widget, row.entry).winfo_reqwidth() for row in rows)
        check_width = max(cast(ttk.Widget, row.check).winfo_reqwidth() for row in rows)
        paddings = 3 * (CELL_PADX * 2)  # padx of 2 on both sides of the 3 cells of a row

        label_width = max(
            LABEL_MIN_WIDTH,
            self._canvas.winfo_width() - entry_width - check_width - paddings - LABEL_MARGIN,
        )

        for row in rows:
            row.label["wraplength"] = label_width

    def _scroll(self, event: tkEvent) -> None:
        self._canvas.yview_scroll(int(-1 * event.delta / 120), "units")
