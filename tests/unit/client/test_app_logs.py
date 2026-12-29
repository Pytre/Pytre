"""
Tests for Pytre_Client/app_logs.py: the extractions window, its columns and their sort
"""

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import cast

import pytest

from Pytre_Client.app_logs import LogsWindow
from Pytre_Core.formats import DisplayFormat
from Pytre_Core.logs_user import LogStats, UserLogs
from Pytre_Core.user_prefs import UserPrefs

NBSP = "\u00a0"  # the French thousands separator
FRENCH_FORMAT = DisplayFormat(date_format="%d/%m/%Y", thousands_separator=NBSP, decimal_separator=",")
ENGLISH_FORMAT = DisplayFormat(date_format="%Y-%m-%d", thousands_separator=",", decimal_separator=".")


@pytest.fixture
def user_logs(tmp_path):
    """Three executions, listed from the most recent:
    - Q1 on 01/02/2026 at 14:05:00, without an end so without duration, 5 rows;
    - Q1 on 01/02/2026 at 08:15:00, in 65 seconds, 12345 rows;
    - Q2 on 31/01/2026 at 14:05:00, in 59 seconds, 999 rows."""
    logs = UserLogs(tmp_path / "user.db")

    def insert(query: str, start: datetime, secs: float | None, nb_rows: int) -> None:
        end = start + timedelta(seconds=secs) if secs is not None else None
        logs.insert_exec("SRV", query, start, end, nb_rows)

    insert("Q2", datetime(2026, 1, 31, 14, 5), 59, 999)
    insert("Q1", datetime(2026, 2, 1, 8, 15), 65, 12345)
    insert("Q1", datetime(2026, 2, 1, 14, 5), None, 5)
    return logs


@pytest.fixture
def open_window(root, user_logs):
    """Opens the extractions window on the executions of user_logs, in the display format given"""
    windows: list[LogsWindow] = []

    def open_it(display_format: DisplayFormat) -> LogsWindow:
        user_prefs = cast(UserPrefs, SimpleNamespace(display_format=display_format))  # only its display format is read
        win = LogsWindow(user_logs, user_prefs, parent=root)
        win.withdraw()
        windows.append(win)
        return win

    yield open_it

    for win in windows:
        win.destroy()


@pytest.fixture
def window(open_window):
    """The extractions window on the executions of user_logs, in the French display format"""
    return open_window(FRENCH_FORMAT)


def _column(win: LogsWindow, col: str) -> list[str]:
    """Texts of `col`, in the order the rows are shown"""
    return [win.tree.set(iid, col) for iid in win.tree.get_children()]


# ================================================================================
# Values shown
# ================================================================================


@pytest.mark.unit
def test_num_starts_at_one(window):
    assert _column(window, "num") == ["1", "2", "3"]


@pytest.mark.unit
def test_num_starts_at_one_in_the_stats_view(window):
    window.show_all_stats()

    assert _column(window, "num") == ["1", "2"]


@pytest.mark.unit
def test_date_column_shows_the_date_in_the_format_of_the_language_and_the_time(window):
    assert _column(window, "date") == ["01/02/2026 at 14:05:00", "01/02/2026 at 08:15:00", "31/01/2026 at 14:05:00"]


@pytest.mark.unit
def test_last_date_column_of_the_stats_view_shows_the_date_and_the_time(window):
    window.show_all_stats()

    last_dates = dict(zip(_column(window, "query"), _column(window, "last_date"), strict=True))
    assert last_dates == {"Q1": "01/02/2026 at 14:05:00", "Q2": "31/01/2026 at 14:05:00"}


@pytest.mark.unit
@pytest.mark.parametrize(("display_format", "expected"), [(FRENCH_FORMAT, f"12{NBSP}345"), (ENGLISH_FORMAT, "12,345")])
def test_rows_show_the_thousands_separator_of_the_language(open_window, display_format, expected):
    assert _column(open_window(display_format), "nb_rows") == ["5", expected, "999"]


@pytest.mark.unit
def test_number_of_runs_of_a_query_shows_the_thousands_separator_of_the_language(window, monkeypatch):
    stats = LogStats()
    stats.server, stats.query, stats.nb_run, stats.min_run, stats.max_run = "SRV", "Q1", 12345, 59, 65
    stats.last_run = datetime(2026, 2, 1, 14, 5)
    monkeypatch.setattr(window.user_logs, "get_stats", lambda query=None: [stats])

    window.show_query_stats()

    assert f"Number of runs: 12{NBSP}345" in window.textbox.get("1.0", "end")


# ================================================================================
# Sort
# ================================================================================


@pytest.mark.unit
def test_rows_sort_as_numbers_past_a_thousand(window):
    """Shown with a thousands separator, 12 345 used to break the sort: it sorts on the number, not its text"""
    window.tree_header_click("nb_rows")

    assert _column(window, "nb_rows") == ["5", "999", f"12{NBSP}345"]


@pytest.mark.unit
def test_a_second_click_on_a_column_reverses_its_sort(window):
    window.tree_header_click("nb_rows")
    window.tree_header_click("nb_rows")

    assert _column(window, "nb_rows") == [f"12{NBSP}345", "999", "5"]


@pytest.mark.unit
def test_dates_sort_by_date_then_time_whatever_the_format_of_the_language(window):
    """In the French format, a sort on the text would put 01/02 before 31/01"""
    window.tree_header_click("date")

    assert _column(window, "date") == ["31/01/2026 at 14:05:00", "01/02/2026 at 08:15:00", "01/02/2026 at 14:05:00"]


@pytest.mark.unit
def test_durations_sort_as_seconds_the_empty_ones_last(window):
    window.tree_header_click("duration")

    assert _column(window, "duration") == ["0 min 59", "1 min 05", ""]


@pytest.mark.unit
def test_runs_of_the_stats_view_sort_as_numbers(window):
    window.show_all_stats()
    window.tree_header_click("nb_run")

    assert _column(window, "nb_run") == ["1", "2"]
