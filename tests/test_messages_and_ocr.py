"""Recognised text where the eye sees it, and errors a person can understand."""
from __future__ import annotations

import io

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.main import app
from converters import extract, pdfedit, sign
from converters.errors import UserError

requires_ocr = pytest.mark.skipif(not extract.ocr_enabled(), reason="Tesseract non installato")


@pytest.fixture()
def client():
    return TestClient(app)


@pytest.fixture()
def letter():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 100), "Fattura numero 4821 del mese di marzo", fontsize=16)
        for i in range(7):
            page.insert_text((72, 150 + i * 22), "La consegna avviene entro trenta giorni dalla data", fontsize=12)
        pix = page.get_pixmap(dpi=200)
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples), page.search_for("4821")[0]


def _png(image):
    image.save(out := io.BytesIO(), "PNG")
    return out.getvalue()


@requires_ocr
@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_searchable_layer_sits_on_the_visible_word(letter, rotation):
    image, expected = letter
    with pymupdf.open() as doc:
        size = (842, 595) if rotation in (90, 270) else (595, 842)
        page = doc.new_page(width=size[0], height=size[1])
        page.insert_image(page.rect, stream=_png(image.rotate(rotation, expand=True)))
        page.set_rotation(rotation)
        data = doc.tobytes()
    with pymupdf.open(stream=extract.searchable_pdf(data, "ita"), filetype="pdf") as doc:
        found = doc[0].search_for("4821")[0] * doc[0].rotation_matrix
    assert all(abs(a - b) < 5 for a, b in zip(found, expected))


@requires_ocr
@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_photos_are_read_in_any_direction(client, letter, rotation):
    if "osd" not in extract.ocr_info()["languages"]:
        pytest.skip("Dati di orientamento OCR assenti")
    data = _png(letter[0].rotate(rotation, expand=True))
    assert "Fattura numero 4821" in extract.ocr_image_file(data)


@pytest.mark.parametrize("call,key", [
    (lambda: pdfedit.unprotect(b"no", "x"), "err.pdf_invalid"),
    (lambda: extract.searchable_pdf(b"no") if extract.ocr_enabled() else extract.page_texts(b"no"), "err.pdf_invalid"),
    (lambda: extract.page_texts(b""), "err.pdf_empty"),
    (lambda: sign.generate("  "), "err.name_empty"),
])
def test_common_mistakes_have_a_translated_message(call, key):
    with pytest.raises(UserError) as caught:
        call()
    assert caught.value.key == key


def test_unexpected_failures_do_not_show_technical_text(client, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("code=7: cannot find object in xref (12 0 R)")

    monkeypatch.setattr("converters.tools.merge_pdfs", broken)
    with pymupdf.open() as doc:
        doc.new_page()
        data = doc.tobytes()
    files = [("files", (name, data, "application/pdf")) for name in ("a.pdf", "b.pdf")]
    response = client.post("/api/merge-pdfs", files=files, headers={"X-VersoCon-Lang": "en"})
    assert response.status_code == 500
    assert "xref" not in response.text and "cannot be read" in response.json()["detail"]


def test_only_results_never_downloaded_are_unsaved(client):
    from app import main

    main._UNSAVED.clear()
    with pymupdf.open() as doc:
        doc.new_page()
        doc.new_page()
        data = doc.tobytes()

    def edit(action, **extra):
        return client.post("/api/pdf-edit", files={"file": ("atto.pdf", data)}, data={"action": action, **extra})

    first = edit("rotate", angle="90")
    assert first.status_code == 200, first.text
    second = edit("rotate", angle="180").json()["results"][0]
    assert main.unsaved_results() == 1  # the second edit replaces the first
    client.get(second["download"], headers={"Sec-Fetch-Dest": "image"})
    assert main.unsaved_results() == 1
    client.get(second["download"])
    assert main.unsaved_results() == 0


@pytest.mark.parametrize("count,answer,closes", [(0, 7, True), (2, 7, False), (2, 6, True)])
def test_closing_asks_only_when_something_would_be_lost(monkeypatch, tmp_path, count, answer, closes):
    import ctypes
    import sys
    from types import SimpleNamespace

    import run

    if sys.platform != "win32":
        pytest.skip("Finestra desktop solo su Windows")
    asked = []
    monkeypatch.setattr(run, "unsaved_results", lambda: count)
    monkeypatch.setattr(run.app.state, "preferences_path", tmp_path / "p.db", raising=False)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=SimpleNamespace(
        MessageBoxW=lambda owner, text, title, flags: asked.append(text) or answer)))
    assert run._may_close(SimpleNamespace(native=None)) is closes
    assert len(asked) == (1 if count else 0)
    assert all(str(count) in text for text in asked)
