"""Regressioni del secondo giro di attacco: costi di CPU e RAM decisi dal file.

- VC-R2-01: un PNG da 160 KB che dichiara 169 milioni di pixel veniva decodificato
  per intero (oltre 1 GB di RAM). Il tetto si controlla sull'intestazione.
"""
from __future__ import annotations

import io
import struct
import zlib

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.main import app
from converters import safeimage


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
