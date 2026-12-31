"""
Tests for Pytre_Client/app_users.py - the keys of the custom attributes, apart from the fields of User, and the
deletion of users, without any window
"""

import errno
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest

import Pytre_Client.app_users as app_users
import Pytre_Core.i18n as i18n
from Pytre_Client.app_users import CUSTOM_ATTR_PREFIX, UsersWindow, custom_attr_name
from Pytre_Core.kee import DbNotOpenedError

pytestmark = pytest.mark.unit


# ================================================================================
# Deletion of users
# ================================================================================


@pytest.fixture
def showinfo(monkeypatch) -> Mock:
    mock = Mock()
    monkeypatch.setattr(app_users.messagebox, "showinfo", mock)
    return mock


def _users_window(rows: dict[str, str], failures: dict[str, Exception]) -> SimpleNamespace:
    """What UsersWindow.user_delete() uses of its window: the tree listing `rows` (uuid -> username), all selected
    and the deletion confirmed, and the users whose deletion raises the error `failures` gives for their uuid"""
    tree = Mock()
    tree.selection.return_value = tuple(rows)
    tree.item.side_effect = lambda item, _option: (rows[item],)

    def find_user_by_uuid(uuid: str) -> Mock:
        return Mock(exists=True, delete=Mock(side_effect=failures.get(uuid)))

    window = SimpleNamespace(tree=tree, users=Mock(find_user_by_uuid=Mock(side_effect=find_user_by_uuid)))
    window._delete_confirm = lambda _items: True
    window._tree_cols = lambda: {"username": {}}
    window._delete_after_msg = lambda nb_ok, errors: UsersWindow._delete_after_msg(_as_window(window), nb_ok, errors)
    return window


def _as_window(window: SimpleNamespace) -> UsersWindow:
    return cast(UsersWindow, window)


def test_a_user_failing_to_be_deleted_doesnt_stop_the_others(showinfo):
    """Each failure told with the user's id and why, after those deleted"""
    window = _users_window({"u1": "jdupont", "u2": "mmartin"}, failures={"u1": DbNotOpenedError()})

    UsersWindow.user_delete(_as_window(window))

    window.tree.delete.assert_called_once_with("u2")
    _, kwargs = showinfo.call_args
    expected = "1 user has been deleted and 1 couldn't be:\njdupont: The settings database isn't opened"
    assert kwargs["message"] == expected


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (DbNotOpenedError(), str(DbNotOpenedError())),
        (OSError(errno.ENOSPC, "disk full"), "no space left on the disk"),  # the app's own text, not the system's
        (LookupError("User not found"), "User not found"),
    ],
    ids=["DbNotOpenedError", "OSError", "LookupError"],
)
def test_no_user_deleted_tells_why(showinfo, error, shown):
    window = _users_window({"u1": "jdupont"}, failures={"u1": error})

    UsersWindow.user_delete(_as_window(window))

    window.tree.delete.assert_not_called()
    _, kwargs = showinfo.call_args
    assert kwargs["message"] == f"No user could be deleted:\njdupont: {shown}"


def test_the_failures_of_a_deletion_are_shown_translated(monkeypatch, showinfo):
    """Their text stays in English for the logs: translated_msg() gives the one shown"""
    window = _users_window({"u1": "jdupont"}, failures={"u1": DbNotOpenedError()})
    monkeypatch.setattr(i18n, "_", lambda text: f"<{text}>")

    UsersWindow.user_delete(_as_window(window))

    _, kwargs = showinfo.call_args
    assert kwargs["message"].endswith("\njdupont: <The settings database isn't opened>")


# ================================================================================
# Keys of the custom attributes
# ================================================================================


@pytest.mark.parametrize("name", ["service", "admin", "display_name"])
def test_the_key_of_a_custom_attribute_gives_back_its_name(name):
    """Even a custom attribute named like a field of User keeps its own key"""
    assert custom_attr_name(CUSTOM_ATTR_PREFIX + name) == name


@pytest.mark.parametrize("key", ["username", "admin", "display_name", "sso_linked"])
def test_the_key_of_a_field_of_user_is_no_custom_attribute(key):
    assert custom_attr_name(key) is None
