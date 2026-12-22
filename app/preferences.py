"""Per-user desktop preferences shared by successive local sessions."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, StrictBool


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: Literal["it", "en", "es", "fr", "de", "pt", "zh", "ja"] | None = None
    theme: Literal["pro", "light", "manga"] | None = None
    onboarded: StrictBool | None = None
    update_check: StrictBool | None = None


def user_preferences_path() -> Path:
    if sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return root / "VersoCon" / "preferences.sqlite3"


def read_preferences(path: Path) -> Preferences:
    try:
        if not path.is_file():
            return Preferences()
        with closing(sqlite3.connect(path, timeout=1.5)) as db:
            rows = db.execute("SELECT key, value FROM preferences").fetchall()
        data = {key: json.loads(value) for key, value in rows if key in Preferences.model_fields}
        return Preferences.model_validate(data)
    except (OSError, sqlite3.Error, ValueError):
        return Preferences()


def write_preferences(path: Path, changes: Preferences) -> None:
    values = changes.model_dump(exclude_none=True)
    if not values:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=1.5)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS preferences (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.executemany(
            "INSERT INTO preferences(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            [(key, json.dumps(value)) for key, value in values.items()],
        )
