"""Regressioni VC-01: un PDF minuscolo con pagine enormi non deve chiedere gigabyte di RAM.

`get_pixmap` è osservato: si calcola la dimensione richiesta e la chiamata viene
interrotta oltre il tetto, così il test dimostra il limite senza allocare nulla.
"""
from __future__ import annotations

import math

import pymupdf
import pytest

from converters import documents, extract, pdfedit, raster, scan

ABORT_ABOVE = raster.MAX_RASTER_PIXELS


class _TooBig(Exception):
    pass


@pytest.fixture()
def pixmaps(monkeypatch):
    seen: list[int] = []
    original = pymupdf.Page.get_pixmap

    def spy(self, *args, matrix=None, dpi=None, clip=None, **kwargs):
        rect = pymupdf.Rect(clip) & self.rect if clip is not None else self.rect
        zoom = dpi / 72.0 if dpi else (abs(matrix.a) if matrix is not None else 1.0)
        px = raster.raster_pixels(rect.width, rect.height, zoom)
        seen.append(px)
        if px > ABORT_ABOVE:
            raise _TooBig(px)
        return original(self, *args, matrix=matrix, dpi=dpi, clip=clip, **kwargs)

    monkeypatch.setattr(pymupdf.Page, "get_pixmap", spy)
    return seen


def _pdf(width: float, height: float, *, dark_scan: bool = False) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=width, height=height)
    if dark_scan:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8), False)
        pix.clear_with(0)
        page.insert_image(page.rect, pixmap=pix)
    return doc.tobytes()


HUGE = 18000  # ~600 byte di PDF; a 150 dpi sarebbero 1,4 miliardi di pixel


def test_fit_zoom_leaves_normal_pages_alone():
    a4 = pymupdf.paper_rect("a4")
    assert raster.fit_zoom(a4.width, a4.height, 600 / 72) == 600 / 72
    a3 = pymupdf.paper_rect("a3")
    assert raster.fit_zoom(a3.width, a3.height, 600 / 72) == 600 / 72


@pytest.mark.parametrize("w,h", [(HUGE, HUGE), (14400, 14400), (3, 10**7), (10**7, 10**7)])
def test_fit_zoom_respects_cap(w, h):
    z = raster.fit_zoom(w, h, 600 / 72)
    assert 0 < z and raster.raster_pixels(w, h, z) <= raster.MAX_RASTER_PIXELS


@pytest.mark.parametrize("bad", [math.nan, math.inf])
def test_fit_zoom_rejects_invalid(bad):
    with pytest.raises(ValueError):
        raster.fit_zoom(bad, 10, 1)


def test_pdf_to_images_huge_page_is_capped(pixmaps):
    out = documents.pdf_to_images(_pdf(HUGE, HUGE), "png", 150)
    assert len(out) == 1 and max(pixmaps) <= raster.MAX_RASTER_PIXELS


def test_pdf_to_images_a4_keeps_requested_dpi(pixmaps):
    a4 = pymupdf.paper_rect("a4")
    documents.pdf_to_images(_pdf(a4.width, a4.height), "png", 300)
    assert max(pixmaps) == raster.raster_pixels(a4.width, a4.height, 300 / 72)


def test_scan_clean_huge_page_is_capped(pixmaps):
    pytest.importorskip("cv2")
    scan.clean_pdf(_pdf(HUGE, HUGE), dpi=200, deskew=False)
    assert max(pixmaps) <= raster.MAX_WORK_PIXELS


def test_ocr_render_huge_page_is_capped(pixmaps):
    png = extract.page_image_png(_pdf(HUGE, HUGE), 0, 150)
    assert png.startswith(b"\x89PNG") and max(pixmaps) <= raster.MAX_WORK_PIXELS


def test_ocr_upscale_of_thin_page_is_capped():
    from io import BytesIO
    from PIL import Image

    png = extract.page_image_png(_pdf(3, 14400), 0, 150)
    with Image.open(BytesIO(png)) as img:
        assert img.width * img.height <= raster.MAX_WORK_PIXELS


def test_dark_scan_sample_of_huge_page_is_capped(pixmaps):
    page = pymupdf.open(stream=_pdf(200000, 200000, dark_scan=True))[0]
    extract._dark_scan(page)
    assert pixmaps and max(pixmaps) <= 4_000_000


def test_editor_preview_was_already_capped(pixmaps):
    pdfedit.render_page_png(_pdf(HUGE, HUGE), 1, 300)
    assert max(pixmaps) <= pdfedit.MAX_PREVIEW_PIXELS + 2 * HUGE
