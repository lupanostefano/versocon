"""Regressioni del secondo giro di attacco: costi di CPU e RAM decisi dal file.

- VC-R2-01: un PNG da 160 KB che dichiara 169 milioni di pixel veniva decodificato
  per intero (oltre 1 GB di RAM). Il tetto si controlla sull'intestazione.
- VC-R2-02: una griglia 400x400 in un PDF da 88 KB, o migliaia di trattini
  separati, tenevano occupata la ricerca delle tabelle per minuti. Griglia e
  numero di disegni si misurano e il file si rifiuta prima.
- La lingua OCR non può essere un percorso verso un altro file .traineddata.
"""
from __future__ import annotations

import io
import struct
import subprocess
import time
import zlib

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.main import app
from converters import extract, safeimage, tabular


def _grey_png(width: int, height: int) -> bytes:
    """PNG valido tutto nero: pochi KB per milioni di pixel."""
    z = zlib.compressobj(9)
    row = b"\x00" * (width + 1)
    body = b"".join(z.compress(row) for _ in range(height)) + z.flush()

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", body) + chunk(b"IEND", b"")


@pytest.fixture(scope="module")
def bomb() -> bytes:
    return _grey_png(13000, 13000)  # 169 MP: sotto il blocco di Pillow, sopra il nostro


def test_bomb_is_small_but_declares_huge_image(bomb):
    assert len(bomb) < 200_000
    with Image.open(io.BytesIO(bomb)) as img:
        assert img.width * img.height > safeimage.MAX_INPUT_PIXELS


def test_open_image_refuses_oversized_header_without_decoding(bomb, monkeypatch):
    def no_decode(self, *a, **k):
        raise AssertionError("decodifica avviata")

    safeimage.allowed_formats()  # i plugin si registrano prima di osservare load()
    monkeypatch.setattr(Image.Image, "load", no_decode)
    with pytest.raises(safeimage.ImageTooLargeError):
        safeimage.open_image(io.BytesIO(bomb))


def test_open_image_accepts_large_real_photo_size():
    # 108 MP, come le foto dei telefoni con sensore da 108 MP: solo intestazione
    with safeimage.open_image(io.BytesIO(_grey_png(12000, 9000))) as img:
        assert img.size == (12000, 9000)


def test_pillow_hard_limit_is_not_below_ours():
    assert Image.MAX_IMAGE_PIXELS >= safeimage.MAX_INPUT_PIXELS


def test_convert_endpoint_reports_bomb_as_file_error(bomb):
    client = TestClient(app)
    r = client.post("/api/convert", files={"files": ("foto.png", bomb, "image/png")}, data={"fmt": "jpeg"})
    entries = r.json().get("results", []) if r.status_code == 200 else []
    assert r.status_code in (200, 400, 422)
    assert not any("download" in e for e in entries)
    assert "troppo grande" in r.text


def _grid_pdf(n: int) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=2000, height=2000)
    step = 1900 / n
    for i in range(n + 1):
        page.draw_line((50, 50 + i * step), (1950, 50 + i * step))
        page.draw_line((50 + i * step, 50), (50 + i * step, 1950))
    page.insert_text((60, 60), "x")
    return doc.tobytes(garbage=3, deflate=True)


def test_huge_ruled_grid_is_refused_before_table_search(monkeypatch):
    called = []
    monkeypatch.setattr(pymupdf.Page, "find_tables", lambda self, *a, **k: called.append(1))
    data = _grid_pdf(400)
    assert len(data) < 150_000
    start = time.monotonic()
    with pytest.raises(tabular.TabularError, match="table.limit"):
        tabular.preview(data, "pdf", "comma", "utf8", 1, 1)
    assert not called and time.monotonic() - start < 5


def test_too_many_vector_segments_are_refused(monkeypatch):
    monkeypatch.setattr(tabular, "MAX_PDF_SEGMENTS", 50)
    page = pymupdf.open(stream=_grid_pdf(30))[0]
    assert tabular._ruled_grid_cells(page) > tabular.MAX_PDF_GRID_CELLS


def _dash_pdf(count: int) -> bytes:
    """Trattini da 1 pt che non si uniscono: il costo di find_tables cresce col quadrato."""
    doc = pymupdf.open()
    page = doc.new_page(width=2000, height=2000)
    ops = [f"{50 + (i % 950) * 2} {1950 - (i // 950) * 10} m {51 + (i % 950) * 2} {1950 - (i // 950) * 10} l S"
           for i in range(count)]
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, ("0 G 0.5 w " + " ".join(ops)).encode())
    page.set_contents(xref)
    return doc.tobytes(garbage=3, deflate=True)


def test_flood_of_separate_drawings_is_refused_quickly():
    data = _dash_pdf(20_000)
    start = time.monotonic()
    with pytest.raises(tabular.TabularError, match="table.limit"):
        tabular.preview(data, "pdf", "comma", "utf8", 1, 1)
    assert time.monotonic() - start < 5


def test_large_but_normal_table_still_converts():
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    rows, cols = 40, 12
    cw, rh = 800 / cols, 550 / rows
    for r in range(rows + 1):
        page.draw_line((20, 20 + r * rh), (820, 20 + r * rh))
    for c in range(cols + 1):
        page.draw_line((20 + c * cw, 20), (20 + c * cw, 570))
    for r in range(rows):
        for c in range(cols):
            page.insert_text((22 + c * cw, 20 + (r + 0.8) * rh), f"{r}-{c}", fontsize=7)
    data = doc.tobytes()
    assert tabular._ruled_grid_cells(doc[0]) == rows * cols
    result = tabular.preview(data, "pdf", "comma", "utf8", 1, 1)
    assert result["table_count"] == 1


@pytest.mark.parametrize("lang", ["../../evil", "C:/x/ita","ita eng", "-psm", "", "ita+eng+deu+fra+spa"])
def test_ocr_language_must_be_a_tessdata_name(lang, monkeypatch):
    monkeypatch.setattr(extract, "_run_tesseract", lambda *a, **k: pytest.fail("tesseract avviato"))
    with pytest.raises(ValueError, match="non valida"):
        extract._recognize("tesseract", b"", lang, "txt")


@pytest.mark.parametrize("lang", ["ita", "eng", "ita+eng", "chi_sim"])
def test_ocr_valid_languages_reach_tesseract(lang, monkeypatch):
    seen = []

    def fake(tess, *args, image=None):
        seen.append(args)
        return subprocess.CompletedProcess(args, 0, b"ok", b"")

    monkeypatch.setattr(extract, "_run_tesseract", fake)
    assert extract._recognize("tesseract", b"", lang, "txt") == b"ok"
    assert seen[0][:4] == ("stdin", "stdout", "-l", lang)
