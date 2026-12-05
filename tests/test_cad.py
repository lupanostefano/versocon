import os
from pathlib import Path
import subprocess
import sys

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app import main
from converters import cad
from converters import cad_process


@pytest.fixture
def client(monkeypatch, tmp_path):
    output = tmp_path / "output"
    output.mkdir()
    monkeypatch.setattr(main, "OUT_DIR", output)
    return TestClient(main.app, headers={"X-VersoCon-Lang": "en"})


@pytest.fixture
def decoded(monkeypatch):
    import ezdxf
    from converters import cad_render

    doc = ezdxf.new("R2000", units=4)
    model = doc.modelspace()
    model.add_line((0, 0), (100, 0))
    model.add_circle((50, 25), 5)
    monkeypatch.setattr(cad, "engine_path", lambda: Path(sys.executable))
    monkeypatch.setattr(cad, "_run_worker", lambda _, __, paper: cad_render._sheets(doc, paper))
    return doc


def inspect(client, payload=b"AC1015" + b"x" * 100, **form):
    return client.post("/api/cad-inspect", files={"file": ("Plàn côtes.dwg", payload)}, data=form)


def test_missing_engine_and_invalid_signature(client, monkeypatch):
    monkeypatch.delenv("VERSOCON_DWG2DXF", raising=False)
    assert client.get("/api/cad-engine").json() == {"available": False}
    assert inspect(client, b"not dwg").status_code == 400
    assert inspect(client).status_code == 501
    assert not list(main.OUT_DIR.iterdir())


def test_preview_is_vector_and_is_the_download(client, decoded):
    response = inspect(client, paper="A4")
    assert response.status_code == 200, response.text
    result, = response.json()["results"]
    assert result["layout"] == "Model" and result["paper"] == "A4"
    assert result["scale"] == "fit" and result["issues"] == []
    download = client.get(result["download"])
    assert download.status_code == 200
    assert download.content == (main.OUT_DIR / result["name"]).read_bytes()
    with pymupdf.open(stream=download.content, filetype="pdf") as pdf:
        page = pdf[0]
        assert page.rect.width * 25.4 / 72 == pytest.approx(297, abs=.01)
        assert page.rect.height * 25.4 / 72 == pytest.approx(210, abs=.01)
        assert not page.get_images()
        strokes = [g for g in page.get_drawings() if g["type"] == "s"]
        assert len(strokes) == 2
        line = next(g for g in strokes if g["items"][0][0] == "l")
        assert line["rect"].width * 25.4 / 72 == pytest.approx(277, abs=.01)


def test_blocked_layout_reports_fonts_links_and_unsupported_geometry(client, decoded):
    from ezdxf import xref

    model = decoded.modelspace()
    decoded.styles.new("CAD", dxfattribs={"font": "missing.shx"})
    model.add_text("A", dxfattribs={"style": "CAD"})
    xref.define(decoded, "Window links", r"never\open\windows.dwg")
    model.add_blockref("Window links", (0, 0))
    model.add_3dface([(0, 0), (1, 0), (1, 1), (0, 1)])
    result, = inspect(client).json()["results"]
    assert "download" not in result
    assert {(i["code"], i["item"]) for i in result["issues"]} >= {
        ("cad.font", "missing.shx"), ("cad.reference", "Window links"), ("cad.primitive", "3DFACE"),
    }
    assert not list(main.OUT_DIR.iterdir())


def test_realized_paper_scale_and_blocked_sibling_are_independent(client, decoded):
    sheet = decoded.layout("Layout1")
    sheet.page_setup(size=(297, 210), margins=(10, 10, 10, 10), units="mm", scale=(1, 2))
    sheet.add_line((20, 20), (120, 20))
    blocked = decoded.layouts.new("External")
    blocked.add_line((0, 0), (100, 0))
    blocked.dxf_layout.dxf.current_style_sheet = r"somedir\print.ctb"
    response = inspect(client)
    assert response.is_success, response.text
    layouts = {row["layout"]: row for row in response.json()["results"]}
    assert layouts["Layout1"]["scale"] == "1:2"
    assert "download" not in layouts["External"]
    assert {"code": "cad.style", "item": r"somedir\print.ctb"} in layouts["External"]["issues"]
    with pymupdf.open(stream=client.get(layouts["Layout1"]["download"]).content, filetype="pdf") as pdf:
        line, = [g for g in pdf[0].get_drawings() if g["type"] == "s"]
        assert line["rect"].width * 25.4 / 72 == pytest.approx(50, abs=.01)


def test_process_budget_stops_work(monkeypatch, tmp_path):
    monkeypatch.setattr(cad, "TIMEOUT", .1)
    with pytest.raises(cad.CadError, match="cad.timeout"):
        cad._run([sys.executable, "-c", "import time; time.sleep(20)"], tmp_path, tmp_path / "drawing.dxf")


def test_decoder_output_budget(monkeypatch, tmp_path):
    monkeypatch.setattr(cad, "MAX_INTERMEDIATE", 100)
    target = tmp_path / "drawing.dxf"
    with pytest.raises(cad.CadError, match="cad.limit"):
        cad._run([sys.executable, "-c", "open('drawing.dxf','wb').write(b'x'*1024)"], tmp_path, target)


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object")
def test_worker_job_enforces_memory(monkeypatch, tmp_path):
    monkeypatch.setattr(cad_process, "MEMORY_BYTES", 72 * 1024 * 1024)
    command = [sys.executable, "-c", """
import sys
sys.stdin.read(1)
try:
    data = bytearray(128 * 1024 * 1024)
except MemoryError:
    sys.exit(23)
"""]
    with subprocess.Popen(command, cwd=tmp_path, stdin=subprocess.PIPE, **cad.NO_WINDOW) as child:
        with cad_process.worker_job(child):
            child.communicate(input=b"1", timeout=5)
        assert child.returncode == 23


def test_real_dwg_corpus(client):
    sample = os.environ.get("VERSOCON_CAD_TEST_DWG")
    if not sample or cad.engine_path() is None:
        pytest.skip("Set the local CAD engine and an Autodesk DWG sample")
    assert inspect(client, b"AC1015" + b"\0" * 100).status_code == 400
    assert not list(main.OUT_DIR.iterdir())
    response = inspect(client, Path(sample).read_bytes())
    assert response.is_success, response.text
    rows = response.json()["results"]
    ready = next((row for row in rows if "download" in row), None)
    assert ready is not None, rows
    with pymupdf.open(stream=client.get(ready["download"]).content, filetype="pdf") as output:
        assert len(output) == 1
        assert len(output[0].get_drawings()) >= 40
        assert not output[0].get_images()
