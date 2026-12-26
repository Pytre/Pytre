from pathlib import Path
from tkinter import filedialog, messagebox

from Pytre_Core.i18n import _
from Pytre_Core.user_prefs import PrefEnum, UserPrefs


def save_as(user_prefs: UserPrefs, parent, src_file: Path | str) -> Path | None:
    if not src_file:
        return None
    elif not Path(src_file).exists():
        messagebox.showerror(_("Error"), _("The source file doesn't exist"), parent=parent)
        return None

    dest = filedialog.asksaveasfilename(
        title=_("Save file as"),
        defaultextension=".csv",
        filetypes=[(_("CSV file"), "*.csv"), (_("All files"), "*.*")],
        initialdir=user_prefs.get(PrefEnum.SAVE_AS_FOLDER),
        initialfile=Path(src_file).name,
        parent=parent,
    )

    if dest:
        Path(dest).write_bytes(Path(src_file).read_bytes())
        user_prefs.set(PrefEnum.SAVE_AS_FOLDER, Path(dest).parent)
        return Path(dest)

    return None


if __name__ == "__main__":
    file = next(file for file in list(Path(".").glob("*")) if file.is_file())
    user_prefs = UserPrefs()
    save_as(user_prefs, None, file)
