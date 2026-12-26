from datetime import date, datetime
from pathlib import Path

from dateutil.relativedelta import relativedelta


def list_old_files(folder: Path, age_in_days: int = 10) -> list[Path]:
    """Return a list of files in 'folder' whose modification date is older than 'age_in_days' days."""

    if not folder.exists():
        return []

    delete_threshold: date = datetime.now().date() + relativedelta(days=-age_in_days)

    old_files: list[Path] = []
    for file in folder.iterdir():
        modification_date = datetime.fromtimestamp(file.stat().st_mtime).date()
        if modification_date < delete_threshold:
            old_files.append(file)

    return old_files


def delete_files(files: list[Path]) -> None:
    """Delete files from a list of files."""
    for file in files:
        if file.is_dir():
            continue
        file.unlink(missing_ok=True)
