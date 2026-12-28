"""Deletion of the files of a folder older than a number of days. Used by the client to clean up its cache folder"""

import logging
from datetime import date, timedelta
from pathlib import Path

from Pytre_Core.utils import log as _log


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


def delete_old_files(folder: Path, age_in_days: int = 10) -> None:
    """Deletes the files of `folder` last modified more than `age_in_days` days ago. Its subfolders are left as they
    are, and a file that can't be deleted, e.g. open in another application, is kept until the next time."""

    if not folder.is_dir():
        return

    errors: dict[str, list[str]] = {}  # reason -> files kept
    delete_threshold: date = date.today() - timedelta(days=age_in_days)

    for file in folder.iterdir():
        try:
            if file.is_file() and date.fromtimestamp(file.stat().st_mtime) < delete_threshold:
                file.unlink(missing_ok=True)
        except OSError as e:
            reason = e.strerror or str(e)
            errors.setdefault(reason, []).append(file.name)

    if errors:
        details = "\n".join(f"- {reason}: {files}" for reason, files in errors.items())
        log(f"Couldn't delete old files from '{folder}':\n{details}", logging.WARNING)
