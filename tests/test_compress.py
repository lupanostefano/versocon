"""Test modulo compress (immagine + PDF) — funzionale, errore, API."""
from __future__ import annotations

import io
import random
import sys
import zipfile
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.main import app  # noqa: E402
from converters import compress as comp  # noqa: E402
from converters import documents as docconv  # noqa: E402


def _noise_png(size=(420, 300), seed=7) -> bytes:
    rng = random.Random(seed)
    img = Image.new("RGB", size, (0, 0, 0))
    px = img.load()
    for y in range(size[1]):
        for x in range(size[0]):
            px[x, y] = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
    b = io.BytesIO()
    img.save(b, format="PNG")
    return b.getvalue()


def _one_page_pdf() -> bytes:
    return docconv.images_to_pdf([("x.png", _noise_png((200, 140), seed=1))])


@pytest.fixture()
def client():
    return TestClient(app)


# ── compress_image: modalità qualità ──
def test_compress_image_quality_smaller_than_png():
    src = _noise_png()
    out, meta = comp.compress_image(src, out_format="jpeg", quality=70)
    assert len(out) > 0
    assert len(out) < len(src), "jpeg dovrebbe pesare meno del png a rumore"
    assert meta["format"] == "jpeg"
    assert meta["width"] == 420 and meta["height"] == 300


def test_compress_image_max_side_reduces():
    src = _noise_png((800, 600))
    out, meta = comp.compress_image(src, out_format="jpeg", quality=80, max_side=300)
    assert max(meta["width"], meta["height"]) <= 300
    with Image.open(io.BytesIO(out)) as im:
        assert max(im.size) <= 300


def test_compress_image_invalid_format_raises():
    with pytest.raises(ValueError):
        comp.compress_image(_noise_png(), out_format="tiff")


def test_compress_image_empty_raises():
    with pytest.raises(ValueError):
        comp.compress_image(b"", out_format="jpeg")


def test_image_is_compressible():
    assert comp.image_is_compressible("a.heic")
    assert comp.image_is_compressible("a.jpg")
    assert comp.image_is_compressible("A.PNG")
    assert not comp.image_is_compressible("doc.pdf")


# ── compress_image: modalità target ──
def test_compress_image_target_respected():
    src = _noise_png((900, 700), seed=11)
    target = 40 * 1024
    out, meta = comp.compress_image(src, out_format="jpeg", target_bytes=target)
    assert meta["reached_target"] is True
    assert len(out) <= target


def test_compress_image_target_larger_than_source():
    src = _noise_png((120, 120), seed=3)  # piccolo
    target = 10 * 1024 * 1024
    out, meta = comp.compress_image(src, out_format="jpeg", target_bytes=target)
    assert meta["reached_target"] is True
    assert len(out) <= target


# ── compress_pdf ──
def test_compress_pdf_preserves_pages():
    src = docconv.images_to_pdf([
        ("a.png", _noise_png((200, 140), 1)),
        ("b.png", _noise_png((200, 140), 2)),
        ("c.png", _noise_png((200, 140), 3)),
    ])
    for lvl in ("low", "medium", "high"):
        out, meta = comp.compress_pdf(src, level=lvl)
        assert meta["pages"] == 3, lvl
        assert len(out) > 0


def test_compress_pdf_invalid_level_raises():
    with pytest.raises(ValueError):
        comp.compress_pdf(_one_page_pdf(), level="extreme")


def test_compress_pdf_empty_raises():
    with pytest.raises(ValueError):
        comp.compress_pdf(b"")


def _smooth_png(size=(600, 420), seed=3) -> bytes:
    """Gradiente morbido: con Deflate si riduce molto (il rumore no)."""
    img = Image.new("RGB", size)
    px = img.load()
    for y in range(size[1]):
        for x in range(size[0]):
            px[x, y] = (
                (x * 255) // size[0],
                (y * 255) // size[1],
                ((x + y) * 255) // (size[0] + size[1]),
            )
    b = io.BytesIO()
    img.save(b, format="PNG")
    return b.getvalue()


def _uncompressed_pdf() -> bytes:
    """PDF con stream non compressi (export 'grezzo', senza alcun filtro)."""
    import pymupdf

    src = docconv.images_to_pdf(
        [("a.png", _smooth_png()), ("b.png", _smooth_png((600, 420), 9))]
    )
    doc = pymupdf.open(stream=src, filetype="pdf")
    try:
        raw = doc.tobytes(expand=True, deflate=0, garbage=0)
    finally:
        doc.close()
    assert raw.count(b"/Filter") == 0, "il fixture deve restare non compresso"
    return raw


def test_compress_pdf_high_non_peggiora_e_riduce_gli_stream_grezzi():
    """Regressione: 'high' peggiorava la compressione (file più grande del grezzo)."""
    raw = _uncompressed_pdf()
    medium, _ = comp.compress_pdf(raw, level="medium")
    high, _ = comp.compress_pdf(raw, level="high")
    assert len(high) < len(raw) * 0.8, f"high non comprime: {len(high)} vs {len(raw)}"
    assert len(high) <= len(medium), f"high ({len(high)}) peggiore di medium ({len(medium)})"


def test_compress_pdf_high_contenuto_invariato():
    """L'effetto: il PDF compresso si apre e le pagine renderizzano contenuto reale."""
    import pymupdf

    raw = _uncompressed_pdf()
    out, meta = comp.compress_pdf(raw, level="high")
    assert meta["pages"] == 2
    doc = pymupdf.open(stream=out, filetype="pdf")
    try:
        assert doc.page_count == 2
        pix = doc[0].get_pixmap(dpi=36)
        assert len(set(pix.samples)) > 8, "pagina bianca o corrotta dopo la compressione"
    finally:
        doc.close()


# ── API: compress-image ──
def test_api_compress_image(client):
    res = client.post(
        "/api/compress-image",
        data={"fmt": "jpeg", "target_bytes": "40960"},
        files=[("file", ("img.png", _noise_png(), "image/png"))],
    )
    assert res.status_code == 200, res.text
    r = res.json()["results"][0]
    assert r["name"].endswith(".jpg")
    assert r["size"] <= 40960
    assert r["src_size"] > 0
    dl = client.get(r["download"])
    assert dl.status_code == 200
    assert dl.headers["content-type"].startswith("image/jpeg")


def test_api_compress_image_quality_mode(client):
    res = client.post(
        "/api/compress-image",
        data={"fmt": "webp", "quality": "60"},
        files=[("file", ("img.png", _noise_png(), "image/png"))],
    )
    assert res.status_code == 200, res.text
    r = res.json()["results"][0]
    assert r["name"].endswith(".webp")


def test_api_compress_image_wrong_type(client):
    res = client.post(
        "/api/compress-image",
        data={"fmt": "jpeg"},
        files=[("file", ("doc.txt", b"hello", "text/plain"))],
    )
    assert res.status_code == 400


def test_api_compress_image_empty(client):
    res = client.post(
        "/api/compress-image",
        data={"fmt": "jpeg"},
        files=[("file", ("empty.png", b"", "image/png"))],
    )
    assert res.status_code == 400


def test_compressed_outputs_download_individually_and_in_zip(client, monkeypatch, tmp_path):
    from app import main

    monkeypatch.setattr(main, "OUT_DIR", tmp_path)
    originals = [("Caffè, #1.png", _noise_png((48, 36))), ("Caffè, #1.png", _noise_png((36, 48)))]
    entries = []
    for name, pixels in originals:
        response = client.post("/api/compress-image", data={"fmt": ".JPEG"}, files={"file": (name, pixels)})
        assert response.status_code == 200, response.text
        entries.append(response.json()["results"][0])
    names = [entry["name"] for entry in entries]
    assert names == ["Caffè, #1_c.jpg", "Caffè, #1_c-2.jpg"]

    response = client.post("/api/download", data={"names": names})
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.namelist() == names
        for entry, size in zip(entries, [(48, 36), (36, 48)]):
            download = client.get(entry["download"])
            assert download.status_code == 200
            data = archive.read(entry["name"])
            assert data == download.content
            with Image.open(io.BytesIO(data)) as converted:
                assert (converted.format, converted.size) == ("JPEG", size)
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(names)


def test_download_selected_zip_applies_the_session_file_boundary(client, monkeypatch, tmp_path):
    from app import main

    monkeypatch.setattr(main, "OUT_DIR", tmp_path)
    (tmp_path / "valid.txt").write_text("hello", encoding="utf-8")
    response = client.post("/api/download", data={"names": ["valid.txt", "missing.txt"]})
    assert response.status_code == 404
    response = client.post("/api/download", data={"names": ["valid.txt", "nested/valid.txt"]})
    assert response.status_code == 404
    response = client.post("/api/download", data={"names": ["valid.txt"] * 501})
    assert response.status_code == 400
    response = client.post("/api/download", data={"names": ["valid.txt"]}, headers={"Origin": "https://example.com"})
    assert response.status_code == 403


# ── API: compress-pdf ──
def test_api_compress_pdf(client):
    src = docconv.images_to_pdf([("a.png", _noise_png((200, 140), 5))])
    res = client.post(
        "/api/compress-pdf",
        data={"level": "medium"},
        files=[("file", ("doc.pdf", src, "application/pdf"))],
    )
    assert res.status_code == 200, res.text
    r = res.json()["results"][0]
    assert r["name"].endswith(".pdf")
    assert r["pages"] == 1
    dl = client.get(r["download"])
    assert dl.status_code == 200
    assert dl.headers["content-type"] == "application/pdf"


def test_api_compress_pdf_wrong_type(client):
    res = client.post(
        "/api/compress-pdf",
        data={"level": "medium"},
        files=[("file", ("img.png", _noise_png(), "image/png"))],
    )
    assert res.status_code == 400


# ── scansioni e foto: il peso scende davvero ────────────────────────────────
def _scan_pdf(dpi: int = 300, fmt: str = "JPEG") -> bytes:
    size = (int(8.27 * dpi), int(11.69 * dpi))
    grain = Image.effect_noise(size, 14).convert("RGB")
    grain.save(raw := io.BytesIO(), fmt, quality=92)
    with pymupdf.open() as doc:
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, stream=raw.getvalue())
        page.insert_text((50, 50), "Testo ricercabile")
        doc.set_toc([[1, "Inizio", 1]])
        return doc.tobytes()


def test_compress_pdf_shrinks_a_scan_and_keeps_text_and_bookmarks():
    raw = _scan_pdf()
    sizes = {}
    for level in ("low", "medium", "high"):
        out, _ = comp.compress_pdf(raw, level)
        sizes[level] = len(out)
        with pymupdf.open(stream=out) as doc:
            assert "Testo ricercabile" in doc[0].get_text()
            assert doc.get_toc() == [[1, "Inizio", 1]]
    assert sizes["high"] < sizes["medium"] < len(raw) * 0.4
    assert sizes["low"] <= len(raw)


def test_compress_never_makes_a_file_heavier():
    once, _ = comp.compress_pdf(_scan_pdf(120), "high")
    assert len(comp.compress_pdf(once, "low")[0]) <= len(once)
    small, _ = comp.compress_image(_png_noise(), "jpeg", quality=20)
    assert len(comp.compress_image(small, "jpeg", quality=95)[0]) <= len(small)


def _png_noise() -> bytes:
    Image.effect_noise((900, 600), 40).convert("RGB").save(raw := io.BytesIO(), "PNG")
    return raw.getvalue()


@pytest.mark.parametrize("fmt", ["jpeg", "webp", "png"])
def test_small_target_reduces_size_before_ruining_quality(fmt):
    out, meta = comp.compress_image(_png_noise(), fmt, target_bytes=25_000)
    assert meta["reached_target"] and len(out) <= 25_000
    assert fmt == "png" or meta["quality"] >= 45


def test_compress_keeps_transparency_in_png():
    Image.new("RGBA", (50, 50), (255, 0, 0, 0)).save(raw := io.BytesIO(), "PNG")
    out, _ = comp.compress_image(raw.getvalue(), "png")
    assert Image.open(io.BytesIO(out)).convert("RGBA").getpixel((3, 3))[3] == 0
