"""
Tests for Pytre_Client/app_csv_picker.py: the choice of the csv preset from the main window
"""

import pytest

from Pytre_Client.app_csv_picker import CsvPresetPicker
from Pytre_Core.csv_prefs import CsvPrefs, CsvPreset
from Pytre_Core.i18n import Language
from Pytre_Core.user_prefs import PrefEnum, UserPrefs


class FakeOutput:
    """The output area of the main window, keeping the messages written"""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def output_tab_aligned(self, txt_message: str) -> None:
        self.messages.append(txt_message)


@pytest.fixture
def output() -> FakeOutput:
    return FakeOutput()


@pytest.fixture
def open_picker(root, output):
    """Creates the picker on preferences saved in the isolated user folder, the user's own"""

    def open_it(user_prefs: UserPrefs | None = None) -> CsvPresetPicker:
        picker = CsvPresetPicker(root, user_prefs=user_prefs or UserPrefs(), output=output)
        picker.grid()
        return picker

    return open_it


def _is_shown(widget) -> bool:
    """Placed in the grid, `grid_remove()` takes it out"""
    return bool(widget.grid_info())


def _choose(picker: CsvPresetPicker, preset: CsvPreset | Language) -> None:
    """Chooses `preset` in the list as the user does"""
    picker._presets_cb.current(picker._presets.index(preset))
    picker._presets_cb.event_generate("<<ComboboxSelected>>")


def _csv_prefs(user_prefs: UserPrefs) -> CsvPrefs:
    return user_prefs.get(PrefEnum.CSV_PREFS)


# ================================================================================
# List shown or hidden
# ================================================================================


@pytest.mark.unit
def test_the_list_is_hidden_at_first(open_picker):
    picker = open_picker()

    assert not _is_shown(picker._presets_cb)
    assert not _is_shown(picker.presets_label)
    assert _is_shown(picker._toggle_button)


@pytest.mark.unit
def test_the_list_is_shown_at_start_as_the_user_left_it(open_picker):
    UserPrefs().set(PrefEnum.CSV_PRESETS_SHOWN, True)

    picker = open_picker()

    assert _is_shown(picker._presets_cb)
    assert _is_shown(picker.presets_label)


@pytest.mark.unit
def test_toggle_shows_then_hides_the_list(open_picker):
    picker = open_picker()

    picker.toggle()
    assert _is_shown(picker._presets_cb)
    assert _is_shown(picker.presets_label)

    picker.toggle()
    assert not _is_shown(picker._presets_cb)
    assert not _is_shown(picker.presets_label)


@pytest.mark.unit
def test_toggle_is_remembered_for_the_next_start(open_picker):
    picker = open_picker()

    picker.toggle()
    assert UserPrefs().get(PrefEnum.CSV_PRESETS_SHOWN) is True

    picker.toggle()
    assert UserPrefs().get(PrefEnum.CSV_PRESETS_SHOWN) is False


@pytest.mark.unit
def test_the_button_stays_usable_with_the_list_greyed(open_picker):
    """The button stays usable during an execution: only the list is greyed"""
    picker = open_picker()

    picker.set_enabled(False)
    picker.toggle()

    assert _is_shown(picker._presets_cb)


# ================================================================================
# Presets offered and the one in use
# ================================================================================


@pytest.mark.unit
def test_the_list_offers_every_preset_with_its_label(open_picker):
    picker = open_picker()
    presets = CsvPrefs().ordered_presets_list()

    assert list(picker._presets_cb["values"]) == [CsvPrefs.label_of(preset) for preset in presets]


@pytest.mark.unit
@pytest.mark.parametrize("preset", [CsvPreset.STANDARD, CsvPreset.CUSTOM, Language.FR])
def test_the_preset_in_use_is_selected_and_its_code_on_the_button(open_picker, preset):
    user_prefs = UserPrefs()
    _csv_prefs(user_prefs).use_preset(preset)

    picker = open_picker(user_prefs)

    assert picker._presets_cb.get() == CsvPrefs.label_of(preset)
    assert picker._toggle_button["text"] == CsvPrefs.code_of(preset)


# ================================================================================
# Choice of a preset
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize("preset", [CsvPreset.STANDARD, CsvPreset.CUSTOM, Language.EN, Language.FR])
def test_a_preset_chosen_is_used_and_saved_at_once(open_picker, preset):
    user_prefs = UserPrefs()
    picker = open_picker(user_prefs)

    _choose(picker, preset)

    assert _csv_prefs(user_prefs).preset is preset
    assert _csv_prefs(UserPrefs()).preset is preset


@pytest.mark.unit
def test_a_preset_chosen_shows_its_code_on_the_button(open_picker):
    picker = open_picker()

    _choose(picker, Language.FR)

    assert picker._toggle_button["text"] == "FR"


@pytest.mark.unit
def test_a_language_chosen_moves_to_the_top_of_the_recent_ones_in_the_list(open_picker):
    """After System, Standard and Custom"""
    picker = open_picker()

    _choose(picker, Language.FR)
    _choose(picker, Language.EN)

    assert list(picker._presets_cb["values"])[3:5] == ["English", "Français"]
    assert picker._presets_cb.get() == "English"


@pytest.mark.unit
def test_a_preset_chosen_shows_its_values_in_the_output(open_picker, output):
    user_prefs = UserPrefs()
    picker = open_picker(user_prefs)

    _choose(picker, Language.FR)

    assert len(output.messages) == 1
    header, *rows = output.messages[0].splitlines()
    expected = [line.partition(":") for line in _csv_prefs(user_prefs).format.describe().splitlines()]
    assert header == "CSV format of the extractions set to:"
    assert [(label, value.strip()) for label, _tab, value in (row.partition(":\t") for row in rows)] == [
        (label, value.strip()) for label, _sep, value in expected
    ]


@pytest.mark.unit
def test_the_values_are_aligned_by_a_tab_after_each_label(open_picker, output):
    """The output area aligns what follows the tab, whatever the width of the translated labels"""
    picker = open_picker()

    _choose(picker, CsvPreset.STANDARD)

    rows = output.messages[0].splitlines()[1:]
    assert len(rows) == 5
    assert all(row.count("\t") == 1 and row.split("\t")[0].endswith(":") for row in rows)


# ================================================================================
# Refresh and greying
# ================================================================================


@pytest.mark.unit
def test_refresh_shows_a_preset_chosen_elsewhere(open_picker):
    """As in the preferences window, the picker being refreshed when it closes"""
    user_prefs = UserPrefs()
    picker = open_picker(user_prefs)

    csv_prefs = _csv_prefs(user_prefs)
    csv_prefs.use_preset(CsvPreset.CUSTOM)
    user_prefs.set(PrefEnum.CSV_PREFS, csv_prefs)
    picker.refresh()

    assert picker._presets_cb.get() == CsvPrefs.label_of(CsvPreset.CUSTOM)
    assert picker._toggle_button["text"] == "CUST"


@pytest.mark.unit
def test_refresh_writes_nothing_in_the_output(open_picker, output):
    picker = open_picker()

    picker.refresh()

    assert output.messages == []


@pytest.mark.unit
def test_set_enabled_greys_the_list_then_makes_it_usable_again(open_picker):
    picker = open_picker()

    picker.set_enabled(False)
    assert picker._presets_cb.instate(["disabled"])

    picker.set_enabled(True)
    assert not picker._presets_cb.instate(["disabled"])
    assert picker._presets_cb.instate(["readonly"])
