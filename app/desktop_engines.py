"""Persist native file selections without exposing executable paths to HTTP."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from threading import Lock
from urllib.parse import urlsplit

from converters import cad, office

_ENGINES = {
    "office": ("VERSOCON_OFFICE_CMD", office.engine_path, "LibreOffice (*.com;*.exe)"),
    "cad": ("VERSOCON_DWG2DXF", cad.engine_path, "LibreDWG (*.exe)"),
}


def restore_engines(path: Path) -> None:
    if not path.is_file():
        return
    try:
        with closing(sqlite3.connect(path, timeout=1.5)) as db:
            for kind, selection in db.execute("SELECT kind, path FROM desktop_engines"):
                if kind in _ENGINES and isinstance(selection, str):
                    variable, _, _ = _ENGINES[kind]
                    os.environ[variable] = selection
    except (OSError, sqlite3.Error):
        return


class EnginePicker:
    """Expose only the native selection action to the local desktop webview."""

    def __init__(self, path, url, dialog_type):
        self._path = path
        self._origin = urlsplit(url).netloc
        self._dialog_type = dialog_type
        self._window = None
        self._lock = Lock()

    def _local_page(self):
        url = urlsplit(self._window.get_current_url() or "")
        return url.scheme == "http" and url.netloc == self._origin

    def choose_engine(self, kind):
        if not isinstance(kind, str) or kind not in _ENGINES or not self._lock.acquire(blocking=False):
            return "unavailable"
        try:
            if not self._local_page():
                return "unavailable"
            variable, validate, file_type = _ENGINES[kind]
            files = self._window.create_file_dialog(self._dialog_type, allow_multiple=False,
                                                    file_types=(file_type,))
            if not files:
                return "cancelled"
            selected = validate(files[0])
            if selected is None or validate(str(selected)) is None:
                return "invalid"
            if not self._local_page():
                return "unavailable"
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self._path, timeout=1.5)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS desktop_engines (kind TEXT PRIMARY KEY, path TEXT NOT NULL)")
                db.execute("INSERT INTO desktop_engines VALUES (?, ?) ON CONFLICT(kind) DO UPDATE SET path = excluded.path",
                           (kind, str(selected)))
            os.environ[variable] = str(selected)
            return "ready"
        except (OSError, RuntimeError, sqlite3.Error, ValueError):
            return "unavailable"
        finally:
            self._lock.release()
