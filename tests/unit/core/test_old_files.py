"""
Tests for Pytre_Core/old_files.py: deletion of the files of a folder older than a number of days
"""

import logging
import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from Pytre_Core.old_files import delete_old_files
from Pytre_Core.utils import LOGGER_ROOT_NAME


def _file_aged(folder: Path, name: str, days: int) -> Path:
    """A file of `folder` last modified `days` days ago"""
    file = folder / name
    file.write_text("content")
    ts = (datetime.now() - timedelta(days=days)).timestamp()
    os.utime(file, (ts, ts))
    return file


@pytest.mark.unit
def test_delete_old_files_ignores_a_missing_folder(tmp_path):
    delete_old_files(tmp_path / "missing")  # no error


@pytest.mark.unit
def test_delete_old_files_deletes_the_old_files_and_keeps_the_recent_ones(tmp_path):
    old_file = _file_aged(tmp_path, "old.csv", 15)
    recent_file = _file_aged(tmp_path, "recent.csv", 2)
    today_file = _file_aged(tmp_path, "today.csv", 0)

    delete_old_files(tmp_path, age_in_days=10)

    assert not old_file.exists()
    assert recent_file.exists()
    assert today_file.exists()


@pytest.mark.unit
def test_delete_old_files_follows_the_age_given(tmp_path):
    file = _file_aged(tmp_path, "file.csv", 5)

    delete_old_files(tmp_path, age_in_days=10)
    assert file.exists()

    delete_old_files(tmp_path, age_in_days=3)
    assert not file.exists()


@pytest.mark.unit
def test_delete_old_files_keeps_the_subfolders(tmp_path):
    subfolder = tmp_path / "subfolder"
    subfolder.mkdir()
    ts = (datetime.now() - timedelta(days=15)).timestamp()
    os.utime(subfolder, (ts, ts))

    delete_old_files(tmp_path, age_in_days=10)

    assert subfolder.is_dir()


@pytest.mark.unit
def test_delete_old_files_keeps_the_files_it_cant_delete_and_logs_them_once_per_reason(tmp_path, monkeypatch, caplog):
    """A file open in another application can't be deleted on Windows: it is kept, the others are still deleted, and
    the files kept for the same reason are logged together"""
    locked_1 = _file_aged(tmp_path, "locked_1.csv", 15)
    locked_2 = _file_aged(tmp_path, "locked_2.csv", 15)
    deletable = _file_aged(tmp_path, "deletable.csv", 15)

    real_unlink = Path.unlink

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name.startswith("locked"):
            raise PermissionError(13, "Permission denied", str(self))
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)

    with caplog.at_level(logging.WARNING, logger=LOGGER_ROOT_NAME):
        delete_old_files(tmp_path, age_in_days=10)

    assert locked_1.exists()
    assert locked_2.exists()
    assert not deletable.exists()

    warnings = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    lines = warnings[0].splitlines()
    assert lines[0] == f"Couldn't delete old files from '{tmp_path}':"
    assert len(lines) == 2  # one line for the only reason
    assert lines[1].startswith("- Permission denied: ")
    assert "'locked_1.csv'" in lines[1]
    assert "'locked_2.csv'" in lines[1]


@pytest.mark.unit
def test_delete_old_files_logs_nothing_when_every_file_is_deleted(tmp_path, caplog):
    _file_aged(tmp_path, "old.csv", 15)

    with caplog.at_level(logging.WARNING, logger=LOGGER_ROOT_NAME):
        delete_old_files(tmp_path, age_in_days=10)

    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]
