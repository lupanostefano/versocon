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
from converters import cad_windows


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


def inspect(client, payload=b"AC1015" + b"x" * 100, fonts=(), **form):
    files = [("file", ("Plàn côtes.dwg", payload)), *(("fonts", font) for font in fonts)]
    return client.post("/api/cad-inspect", files=files, data=form)


def test_explicit_font_and_glyph_coverage(client, decoded, monkeypatch, cad_font_files):
    from converters import cad_render
    from converters.cad_fonts import ExplicitFonts

    monkeypatch.setattr(cad, "_run_worker",
                        lambda _, work, paper: cad_render._sheets(decoded, paper, ExplicitFonts(work / "fonts")))
    for path in cad_font_files:
        style = path.suffix[1:]
        decoded.styles.new(style, dxfattribs={"font": path.name.upper()})
        decoded.modelspace().add_text("A x", dxfattribs={"style": style, "insert": (20, 10), "height": 8})
    fonts = [(path.name, path.read_bytes()) for path in cad_font_files]
    blocked, = inspect(client, fonts=fonts[:1]).json()["results"]
    assert blocked["issues"][0]["code"] == "cad.font" and "download" not in blocked
    ready, = inspect(client, fonts=fonts).json()["results"]
    assert ready["issues"] == []
    with pymupdf.open(stream=client.get(ready["download"]).content, filetype="pdf") as out:
        assert not out[0].get_fonts()  # Glyph outlines, with no supplied font embedded.
        assert sum(len(group["items"]) for group in out[0].get_drawings()) >= 12
    decoded.modelspace().add_text("Ω", dxfattribs={"style": "ttf"})
    blocked, = inspect(client, fonts=fonts).json()["results"]
    assert blocked["issues"][0]["code"] == "cad.font_glyph"
    assert "U+03A9" in blocked["issues"][0]["item"] and "download" not in blocked


@pytest.mark.parametrize("names", [("../fixture.shx",), ("fixture.ttf:stream",), ("CON.ttf",),
                                   ("fixture.shx", "Fixture.SHX"), ("fixture.otf",)])
def test_rejects_unsafe_font_selection(client, decoded, names):
    assert inspect(client, fonts=[(name, b"dummy") for name in names]).status_code == 400


def test_rejects_bad_font_content_and_size(client, decoded, monkeypatch):
    from converters import cad_render
    from converters.cad_fonts import ExplicitFonts

    monkeypatch.setattr(cad, "_run_worker",
                        lambda _, work, paper: cad_render._sheets(decoded, paper, ExplicitFonts(work / "fonts")))
    assert inspect(client, fonts=[("broken.shx", b"not a font")]).status_code == 400
    monkeypatch.setattr(cad, "MAX_FONT_BYTES", 16)
    assert inspect(client, fonts=[("big.shx", b"a" * 17)]).status_code == 413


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


@pytest.mark.parametrize(("paper_scale", "expected"), [(0, (6, 3)), (1, (6, 6))])
def test_dashes_in_rectangular_viewports(client, decoded, paper_scale, expected):
    decoded.header["$PSLTSCALE"] = paper_scale
    decoded.header["$LTSCALE"] = 1.5
    decoded.layers.new("Boundary", dxfattribs={"plot": 0})
    decoded.layers.new("Dash", dxfattribs={"color": 5})
    decoded.linetypes.new("Dashes", dxfattribs={"pattern": [6, 4, -2]})
    decoded.modelspace().delete_all_entities()
    decoded.modelspace().add_line((-35, 0), (35, 0), dxfattribs={"layer": "Dash", "linetype": "Dashes"})
    sheet = decoded.layout("Layout1")
    sheet.page_setup(size=(297, 210), margins=(10, 10, 10, 10))
    for pos, view_height in [(70, 38), (205, 76)]:
        sheet.add_viewport((pos, 130), (100, 38), (0, 0), view_height, dxfattribs={"layer": "Boundary"})
    result = next(row for row in inspect(client).json()["results"] if row["layout"] == "Layout1")
    assert not result["issues"], result
    with pymupdf.open(stream=client.get(result["download"]).content, filetype="pdf") as out:
        rows = [[], []]
        for drawing in out[0].get_drawings():
            if drawing["type"] != "s":
                continue
            assert drawing["color"] == (0, 0, 1)
            for kind, a, b in drawing["items"]:
                assert kind == "l"
                rows[int(a.x * 25.4 / 72 > 130)].append(abs(b.x - a.x) * 25.4 / 72)
        for measured, width in zip(rows, expected, strict=True):
            assert len(measured) >= 4
            assert measured[1:-1] == pytest.approx([width] * (len(measured) - 2), abs=.01)


@pytest.mark.parametrize("paper_last", [False, True])
def test_paper_draw_order_and_model_frozen_layer(client, decoded, paper_last):
    decoded.layers.new("Border", dxfattribs={"plot": 0})
    decoded.layers.new("HiddenLabels")
    decoded.modelspace().delete_all_entities()
    decoded.modelspace().add_text("Omitted by author", dxfattribs={"layer": "HiddenLabels"})
    decoded.modelspace().add_line((-90, 0), (90, 0), dxfattribs={"color": 5})
    sheet = decoded.layout("Layout1")
    sheet.page_setup(size=(297, 210), margins=(10, 10, 10, 10))
    sheet.dxf_layout.dxf.plot_layout_flags &= ~512
    if paper_last:
        sheet.dxf_layout.dxf.plot_layout_flags |= 512
    sheet.add_line((60, 130), (80, 130), dxfattribs={"color": 1})
    view = sheet.add_viewport((70, 130), (100, 38), (0, 0), 38, dxfattribs={"layer": "Border"})
    view.freeze("HiddenLabels")
    result = next(row for row in inspect(client).json()["results"] if row["layout"] == "Layout1")
    assert not result["issues"], result
    with pymupdf.open(stream=client.get(result["download"]).content, filetype="pdf") as out:
        page = out[0]
        visible = [path for path in page.get_drawings(extended=True) if path["type"] == "s"]
        blue, red = (0, 0, 1), (1, 0, 0)
        assert [path["color"] for path in visible] == ([blue, red] if paper_last else [red, blue])
        masks = [path for path in page.get_drawings(extended=True) if path["type"] == "clip"]
        assert any(path["scissor"].width * 25.4 / 72 == pytest.approx(100, abs=.01) for path in masks)


def test_unverified_viewport_blocks_only_its_sheet(client, decoded):
    decoded.layers.new("Boundary")
    sheet = decoded.layout("Layout1")
    sheet.page_setup(size=(297, 210), margins=(10, 10, 10, 10))
    viewport = sheet.add_viewport((70, 130), (100, 38), (0, 0), 38, dxfattribs={"layer": "Boundary"})
    viewport.dxf.flags |= 0x10000
    rows = {row["layout"]: row for row in inspect(client).json()["results"]}
    assert "download" in rows["Model"]
    assert "download" not in rows["Layout1"]
    assert {"code": "cad.viewport", "item": str(viewport.dxf.id)} in rows["Layout1"]["issues"]


def test_model_saved_draw_order_is_kept_in_the_viewport(client, decoded):
    decoded.modelspace().delete_all_entities()
    blue = decoded.modelspace().add_line((-30, 0), (30, 0), dxfattribs={"color": 5})
    red = decoded.modelspace().add_line((-30, 0), (30, 0), dxfattribs={"color": 1})
    decoded.modelspace().set_redraw_order(((blue.dxf.handle, "0"), (red.dxf.handle, "1")))
    sheet = decoded.layout("Layout1")
    sheet.page_setup(size=(297, 210), margins=(10, 10, 10, 10))
    decoded.layers.new("Boundary", dxfattribs={"plot": 0})
    sheet.add_viewport((70, 130), (100, 38), (0, 0), 38, dxfattribs={"layer": "Boundary"})
    result = next(row for row in inspect(client).json()["results"] if row["layout"] == "Layout1")
    with pymupdf.open(stream=client.get(result["download"]).content, filetype="pdf") as out:
        assert [p["color"] for p in out[0].get_drawings() if p["type"] == "s"] == [(1, 0, 0), (0, 0, 1)]


def test_dashes_on_unverified_curves_block_the_layout(client, decoded):
    decoded.linetypes.new("Dashes", dxfattribs={"pattern": [6, 4, -2]})
    decoded.modelspace().add_circle((20, 20), 8, dxfattribs={"linetype": "Dashes"})
    result, = inspect(client).json()["results"]
    assert result["issues"] == [{"code": "cad.linetype", "item": "Dashes"}]
    assert "download" not in result


def test_centered_extents_retain_the_saved_scale(client, decoded):
    sheet = decoded.layout("Layout1")
    sheet.page_setup(size=(297, 210), margins=(10, 10, 10, 10), scale=(1, 2))
    sheet.dxf_layout.dxf.plot_type = 1
    sheet.dxf_layout.dxf.plot_layout_flags |= sheet.PLOT_CENTERED
    sheet.add_line((60, 10), (160, 10))
    sheet.add_line((60, 50), (160, 50))
    result = next(row for row in inspect(client).json()["results"] if row["layout"] == "Layout1")
    assert result["scale"] == "1:2"
    with pymupdf.open(stream=client.get(result["download"]).content, filetype="pdf") as out:
        lines = [p["rect"] for p in out[0].get_drawings() if p["type"] == "s"]
        mm = 25.4 / 72
        assert [line.width * mm for line in lines] == pytest.approx([50, 50], abs=.01)
        assert [(line.x0 + line.x1) * mm / 2 for line in lines] == pytest.approx([148.5, 148.5], abs=.01)


def test_hatch_stays_vector_and_preserves_a_hole(client, decoded):
    sheet = decoded.layout("Layout1")
    sheet.page_setup(size=(297, 210), margins=(10, 10, 10, 10))
    decoded.layers.new("Retino", dxfattribs={"lineweight": 25})
    hatch = sheet.add_hatch(dxfattribs={"layer": "Retino"})
    hatch.set_pattern_fill("TEST", style=0, definition=[(0, (0, 5), (0, 10), [])])
    hatch.paths.add_polyline_path([(0, 0), (100, 0), (100, 90), (0, 90)], is_closed=True, flags=1)
    hatch.paths.add_polyline_path([(40, 30), (60, 30), (60, 60), (40, 60)], is_closed=True, flags=0)
    result = next(row for row in inspect(client).json()["results"] if row["layout"] == "Layout1")
    assert result["issues"] == []
    with pymupdf.open(stream=client.get(result["download"]).content, filetype="pdf") as out:
        assert not out[0].get_images()
        strokes = [g for g in out[0].get_drawings() if g["layer"].casefold() == "retino"]
        mm = 25.4 / 72
        assert [stroke["width"] * mm for stroke in strokes] == pytest.approx([.25], abs=.01)
        lengths = sorted(abs(b.x-a.x) * mm for stroke in strokes for kind, a, b in stroke["items"] if kind == "l")
        assert lengths == pytest.approx([40]*6 + [100]*6, abs=.01)


@pytest.mark.parametrize("failure", ["dense", "open", "dashed", "solid", "edge"])
def test_hatch_blocks_unsupported_geometry_without_partial_pdf(client, decoded, failure):
    model = decoded.modelspace()
    hatch = model.add_hatch()
    if failure != "solid":
        spacing = .0001 if failure == "dense" else 10
        dashes = [2, -2] if failure == "dashed" else []
        hatch.set_pattern_fill("TEST", definition=[(0, (0, 5), (0, spacing), dashes)])
    if failure == "edge":
        hatch.paths.add_edge_path().add_arc((20, 20), 10, 0, 360)
    else:
        hatch.paths.add_polyline_path([(0, 0), (100, 0), (100, 90), (0, 90)], is_closed=failure != "open")
    result, = inspect(client).json()["results"]
    assert result["issues"] == [{"code": "cad.primitive", "item": "HATCH"}]
    assert "download" not in result and not list(main.OUT_DIR.iterdir())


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


def test_decoder_waits_for_a_finished_process_to_leave_the_job(monkeypatch):
    """Windows refuses a new process while the previous one is torn down: the drawing is not damaged."""
    def quota():
        error = OSError("quota")
        error.winerror = 1816
        return error

    answers = [quota(), quota(), "started"]

    def start():
        answer = answers.pop(0)
        if isinstance(answer, OSError):
            raise answer
        return answer

    assert cad_windows._when_slot_is_free(start) == "started"
    calls = []

    def missing():
        calls.append(1)
        raise FileNotFoundError("icacls")

    with pytest.raises(FileNotFoundError):
        cad_windows._when_slot_is_free(missing)
    assert len(calls) == 1
    monkeypatch.setattr(cad_windows, "_SLOT_WAIT", .05)

    def never():
        raise quota()

    with pytest.raises(OSError, match="quota"):
        cad_windows._when_slot_is_free(never)


def test_real_dwg_corpus(client):
    sample = os.environ.get("VERSOCON_CAD_TEST_DWG")
    if not sample or cad.engine_path() is None:
        pytest.skip("Set the local CAD engine and an Autodesk DWG sample")
    assert inspect(client, b"AC1015" + b"\0" * 100).status_code == 400
    assert inspect(client, Path(sample).read_bytes(), fonts=[("False.ttf", b"not a font")]).status_code == 400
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
