import os
from unittest.mock import Mock

import pytest

from app.desktop_engines import EnginePicker, restore_engines


@pytest.mark.parametrize(("kind", "exe", "variable"), [
    ("cad", "dwg2dxf.exe", "VERSOCON_DWG2DXF"),
    ("office", "soffice.exe", "VERSOCON_OFFICE_CMD"),
])
def test_native_engine_selection_persists_without_exposing_path(tmp_path, monkeypatch, kind, exe, variable):
    database = tmp_path / "preferences.sqlite3"
    monkeypatch.delenv(variable, raising=False)
    binary = tmp_path / exe
    binary.touch()
    if kind == "cad":
        (tmp_path / "dwgread.exe").touch()
    picker = EnginePicker(database, "http://127.0.0.1:8000/", 10)
    picker._window = Mock()
    picker._window.get_current_url.return_value = "https://example.com/"
    assert picker.choose_engine(kind) == "unavailable"
    picker._window.create_file_dialog.assert_not_called()
    picker._window.get_current_url.return_value = "http://127.0.0.1:8000/"
    picker._window.create_file_dialog.return_value = None
    assert picker.choose_engine(kind) == "cancelled"
    picker._window.create_file_dialog.return_value = (str(tmp_path / "other.exe"),)
    assert picker.choose_engine(kind) == "invalid"
    assert not database.exists()
    picker._window.create_file_dialog.return_value = (str(binary),)
    assert picker.choose_engine(kind) == "ready"
    assert os.environ.pop(variable) == str(binary.resolve())
    restore_engines(database)
    assert os.environ[variable] == str(binary.resolve())
