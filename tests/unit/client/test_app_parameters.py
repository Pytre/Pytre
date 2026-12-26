"""
Tests for Pytre_Client/app_parameters.py

The parameters area against real (hidden) Tk widgets and real parameters parsed from a DECLARE section, a fake
query standing for the rest of a Query and a fake output area recording what is written in it.
"""

import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest

from Pytre_Client.app_parameters import DEFAULT_TITLE, NO_PARAM_KEY, ParamsFrame
from Pytre_Core.sql_query.parameters import SqlParameters
from Pytre_Core.sql_query.query import Query
from Pytre_Core.user_prefs import DisplayFormat

DECLARE = """DECLARE
@start as date = '2025-01-31',  -- Début
@code as nvarchar(10) = 'ABC',  -- Code||^[A-Z]{3}$
@count as int = 5,  -- Nombre
@flag as int = 1,  -- Actif|CHECK(1, 0)
@kind as int = 1,  -- Type|LIST(1: Social, 2: Fiscal)
@secret as int = 3  -- Secret|HIDE
;"""

ONLY_HIDDEN = """DECLARE
@secret as int = 3  -- Secret|HIDE
;"""


class FakeQuery:
    """The part of a Query the parameters area uses, on real parameters"""

    def __init__(self, declare: str, admin: bool = False) -> None:
        user = Mock()
        user.admin = admin
        french = DisplayFormat(date_format="%d/%m/%Y", decimal_separator=",")  # the tests type French dates
        self.parameters = SqlParameters(french, user, declare)

    def update_values(self, key: str | None = None) -> bool:
        return self.parameters.update_values(key)

    def values_ok(self, key: str | None = None) -> bool:
        return self.parameters.validate(key)


class FakeOutput:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    def output_msg(self, txt_message: str, start_pos: str = "1.0", end_pos: str = "end", tag: str = "") -> None:
        self.messages.append((txt_message, start_pos))


def make_query(declare: str = DECLARE, admin: bool = False) -> Query:
    return cast(Query, FakeQuery(declare, admin))


def event(widget: tk.Misc, event_type: tk.EventType = tk.EventType.FocusOut, keysym: str = "??") -> tk.Event:
    return cast(tk.Event, SimpleNamespace(widget=widget, type=event_type, keysym=keysym))


@pytest.fixture
def output():
    return FakeOutput()


@pytest.fixture
def frame(root, output):
    return ParamsFrame(root, output=output, title_style="TLabel")


@pytest.fixture
def shown(frame, output):
    """The parameters of DECLARE shown, nothing written yet"""
    frame.show(make_query(), "MY_QUERY")
    output.messages.clear()
    return frame


def check_colour(frame: ParamsFrame, key: str) -> str:
    check = frame._param_rows[key].check
    assert check is not None
    return str(check["background"])


def entry_var(frame: ParamsFrame, key: str) -> tk.StringVar:
    var = frame._param_rows[key].entry_var
    assert var is not None
    return var


# ------------------------------------------------------------------------------
# show / clear
# ------------------------------------------------------------------------------


@pytest.mark.unit
def test_starts_with_the_default_title(frame):
    assert frame._title["text"] == DEFAULT_TITLE


@pytest.mark.unit
def test_show_titles_the_area_with_the_query_name(frame):
    frame.show(make_query(), "MY_QUERY")

    assert frame._title["text"] == f"{DEFAULT_TITLE} pour MY_QUERY"


@pytest.mark.unit
def test_show_builds_a_row_per_parameter_shown_with_its_control(frame):
    frame.show(make_query(), "MY_QUERY")

    assert list(frame._param_rows) == ["@start", "@code", "@count", "@flag", "@kind"]  # @secret hidden to a user
    assert type(frame._param_rows["@start"].entry) is ttk.Entry
    assert type(frame._param_rows["@flag"].entry) is ttk.Checkbutton
    combobox = frame._param_rows["@kind"].entry
    assert isinstance(combobox, ttk.Combobox)
    assert combobox.instate(["readonly"])
    assert tuple(combobox["values"]) == ("Social", "Fiscal")
    assert entry_var(frame, "@start").get() == "31/01/2025"
    assert frame._param_rows["@start"].label["text"] == "Début : "


@pytest.mark.unit
def test_show_colours_the_checks_of_valid_default_values_in_green(frame, output):
    frame.show(make_query(), "MY_QUERY")

    assert {key: check_colour(frame, key) for key in frame._param_rows} == dict.fromkeys(frame._param_rows, "green")
    assert output.messages == []


@pytest.mark.unit
def test_a_hidden_parameter_shown_to_an_admin_is_marked_in_red(frame):
    frame.show(make_query(admin=True), "MY_QUERY")

    label = frame._param_rows["@secret"].label
    assert label["text"] == "(*) Secret : "
    assert str(label["foreground"]) == "red"


@pytest.mark.unit
def test_a_query_without_parameter_to_enter_shows_a_message(frame):
    frame.show(make_query(ONLY_HIDDEN), "MY_QUERY")

    assert list(frame._param_rows) == [NO_PARAM_KEY]
    assert frame._param_rows[NO_PARAM_KEY].label["text"] == "Pas de paramètres à renseigner pour cette requête"


@pytest.mark.unit
def test_showing_another_query_replaces_the_rows(shown):
    old_label = shown._param_rows["@start"].label

    shown.show(make_query(ONLY_HIDDEN), "OTHER")

    assert not old_label.winfo_exists()
    assert list(shown._param_rows) == [NO_PARAM_KEY]


@pytest.mark.unit
def test_show_none_clears_the_rows_and_resets_the_title(shown):
    label = shown._param_rows["@start"].label

    shown.show(None)

    assert shown._param_rows == {}
    assert not label.winfo_exists()
    assert shown._title["text"] == DEFAULT_TITLE


@pytest.mark.unit
def test_clear_removes_the_rows_and_forgets_the_query(shown, output):
    entry_var(shown, "@count").set("abc")  # invalid, but no longer read once cleared
    label = shown._param_rows["@count"].label

    shown.clear()

    assert shown._param_rows == {}
    assert not label.winfo_exists()
    assert shown.read_values() is True
    assert output.messages == []


# ------------------------------------------------------------------------------
# read_values
# ------------------------------------------------------------------------------


@pytest.mark.unit
def test_read_values_without_query_is_valid(frame, output):
    assert frame.read_values() is True
    assert output.messages == []


@pytest.mark.unit
def test_read_values_gives_the_query_the_values_entered(frame):
    query = make_query()
    frame.show(query, "MY_QUERY")
    entry_var(frame, "@count").set("12")

    assert frame.read_values() is True
    assert query.parameters.params["@count"].value_cmd == 12
    assert check_colour(frame, "@count") == "green"


@pytest.mark.unit
def test_read_values_appends_each_invalid_value_and_colours_it_in_red(shown, output):
    entry_var(shown, "@count").set("abc")
    entry_var(shown, "@start").set("not a date")

    assert shown.read_values() is False
    assert check_colour(shown, "@count") == "red"
    assert check_colour(shown, "@start") == "red"
    assert [start for _, start in output.messages] == ["end", "end"]  # after each other, nothing replaced
    assert all(msg.endswith("\n") for msg, _ in output.messages)
    assert output.messages[1][0] == "Nombre : abc n'est pas un nombre entier valide\n"


@pytest.mark.unit
def test_read_values_appends_an_unexpected_format_colours_it_in_orange_but_stays_valid(shown, output):
    entry_var(shown, "@code").set("abc")

    assert shown.read_values() is True
    assert check_colour(shown, "@code") == "darkorange"
    assert output.messages == [("Code : abc ne correspond pas au format attendu : ^[A-Z]{3}$\n", "end")]


# ------------------------------------------------------------------------------
# set_enabled
# ------------------------------------------------------------------------------


@pytest.mark.unit
def test_set_enabled_false_disables_every_entry(shown):
    shown.set_enabled(False)

    for key, param_row in shown._param_rows.items():
        assert param_row.entry is not None
        assert param_row.entry.instate(["disabled"]), key


@pytest.mark.unit
def test_set_enabled_true_enables_back_and_keeps_the_list_readonly(shown):
    shown.set_enabled(False)

    shown.set_enabled(True)

    for key, param_row in shown._param_rows.items():
        assert param_row.entry is not None
        assert param_row.entry.instate(["!disabled"]), key
    assert shown._param_rows["@kind"].entry.instate(["readonly"])
    assert shown._param_rows["@start"].entry.instate(["!readonly"])


@pytest.mark.unit
def test_set_enabled_skips_the_no_parameter_message(frame):
    frame.show(make_query(ONLY_HIDDEN), "MY_QUERY")

    frame.set_enabled(False)
    frame.set_enabled(True)


# ------------------------------------------------------------------------------
# input
# ------------------------------------------------------------------------------


@pytest.mark.unit
def test_an_entry_shows_a_date_as_the_query_reads_it(shown, output):
    var = entry_var(shown, "@start")
    var.set("5/1/25")

    shown._on_input(event(shown._param_rows["@start"].entry))

    assert var.get() == "05/01/2025"
    assert check_colour(shown, "@start") == "green"
    assert output.messages == []


@pytest.mark.unit
def test_an_invalid_entry_is_red_and_replaces_the_output(shown, output):
    entry_var(shown, "@count").set("abc")

    shown._on_input(event(shown._param_rows["@count"].entry))

    assert check_colour(shown, "@count") == "red"
    assert output.messages == [("abc n'est pas un nombre entier valide", "1.0")]


@pytest.mark.unit
def test_an_entry_of_unexpected_format_is_orange_and_replaces_the_output(shown, output):
    entry_var(shown, "@code").set("abc")

    shown._on_input(event(shown._param_rows["@code"].entry))

    assert check_colour(shown, "@code") == "darkorange"
    assert output.messages == [("Code : abc ne correspond pas au format attendu : ^[A-Z]{3}$", "1.0")]


@pytest.mark.unit
def test_a_checkbox_is_checked_as_soon_as_it_changes(shown, output):
    entry_var(shown, "@flag").set("off")  # what a click writes

    assert check_colour(shown, "@flag") == "green"
    assert output.messages == []


@pytest.mark.unit
def test_a_list_is_checked_as_soon_as_it_changes(shown):
    query = shown._query
    entry_var(shown, "@kind").set("Fiscal")  # what a choice writes

    assert check_colour(shown, "@kind") == "green"
    assert query.parameters.params["@kind"].value_cmd == 2


@pytest.mark.unit
def test_input_from_a_widget_of_no_parameter_is_ignored(shown, root, output):
    stranger = ttk.Entry(root)

    shown._on_input(event(stranger))

    assert output.messages == []


@pytest.mark.unit
def test_return_checks_the_entry_then_selects_its_text(shown):
    entry = shown._param_rows["@count"].entry
    assert isinstance(entry, ttk.Entry)

    shown._on_input(event(entry, tk.EventType.KeyPress, "Return"))

    assert entry.selection_present()
    assert entry.index("insert") == len(entry.get())


@pytest.mark.unit
def test_focus_selects_the_text_of_an_entry_with_the_cursor_at_its_end(shown):
    entry = shown._param_rows["@code"].entry
    assert isinstance(entry, ttk.Entry)

    shown._on_focus_in(event(entry, tk.EventType.FocusIn))

    assert entry.selection_present()
    assert entry.index("insert") == len("ABC")


@pytest.mark.unit
def test_leaving_an_entry_clears_its_selection(shown):
    entry = shown._param_rows["@code"].entry
    assert isinstance(entry, ttk.Entry)
    entry.select_range(0, "end")

    shown._on_input(event(entry))

    assert not entry.selection_present()


TWO_LISTS = """DECLARE
@kind as int = 1,  -- Type|LIST(1: Social, 2: Fiscal)
@site as int = 1  -- Site|LIST(1: Paris, 2: Lyon)
;"""


@pytest.mark.unit
def test_leaving_a_list_clears_its_own_selection_not_the_last_list_s(frame):
    """Each list clears the selection of its own text when left, whatever the number of lists shown"""
    frame.show(make_query(TWO_LISTS), "MY_QUERY")
    first, last = frame._param_rows["@kind"].entry, frame._param_rows["@site"].entry
    assert isinstance(first, ttk.Combobox) and isinstance(last, ttk.Combobox)
    first.select_range(0, "end")
    last.select_range(0, "end")

    first.event_generate("<FocusOut>")

    assert not first.selection_present()
    assert last.selection_present()
