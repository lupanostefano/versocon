"""Conversione documenti: PDF -> immagini, immagini -> PDF."""
from __future__ import annotations

import io
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

import pymupdf
from PIL import Image

from . import imaging
from .errors import UserError
from .images import open_named
from .pdfdoc import open_pdf
from .raster import fit_zoom

PDF_TO_IMAGE_OUT = ("jpeg", "png", "webp")
IMAGES_TO_PDF_IN = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif", ".heic", ".heif")
MAX_DOC_BYTES = 100 * 1024 * 1024
MAX_DOC_PAGES = 1000
MAX_IMAGES_PER_PDF = 300
DEFAULT_DPI = 150
JPEG_Q = 92
A4 = (595.0, 842.0)  # points, portrait
SCREEN_DPI = 96


def pdf_to_image_ext(out_format: str) -> str:
    o = (out_format or "jpeg").lower().lstrip(".")
    if o == "jpg":
        o = "jpeg"
    if o not in PDF_TO_IMAGE_OUT:
        raise ValueError(f"Formato di uscita non supportato: {out_format}")
    return o


def image_is_supported(filename: str) -> bool:
    return Path(filename).suffix.lower() in IMAGES_TO_PDF_IN


def sanitize_dpi(dpi) -> int:
    try:
        v = int(dpi)
    except (TypeError, ValueError):
        return DEFAULT_DPI
    return max(72, min(600, v))


def iter_pdf_images(
    data: bytes, out_format: str = "jpeg", dpi: int | None = None, quality: int | None = None,
) -> Iterator[bytes]:
    """One image per page, produced one at a time so long documents fit in memory."""
    out = pdf_to_image_ext(out_format)
    doc = open_pdf(data, max_pages=MAX_DOC_PAGES)
    try:
        zoom = sanitize_dpi(dpi) / 72.0
        for page in doc:
            z = fit_zoom(page.rect.width, page.rect.height, zoom)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False)
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            yield imaging.encode(img, out, quality or JPEG_Q, dpi=(z * 72, z * 72))
    finally:
        doc.close()


def pdf_to_images(
    data: bytes, out_format: str = "jpeg", dpi: int | None = None, quality: int | None = None,
) -> list[bytes]:
    """Every page of the PDF as an image."""
    return list(iter_pdf_images(data, out_format, dpi, quality))


def _page_size(width: int, height: int, dpi: tuple[float, float] | None) -> tuple[float, float]:
    """Printed size of the image, never larger than an A4 sheet turned like it."""
    x, y = dpi or (SCREEN_DPI, SCREEN_DPI)
    w, h = width * 72 / x, height * 72 / y
    sheet = A4 if h >= w else A4[::-1]
    scale = min(1.0, sheet[0] / w, sheet[1] / h)
    return w * scale, h * scale


def _pdf_image(img: Image.Image, raw: bytes, max_side: int | None) -> tuple[bytes, tuple[int, int]]:
    """Bytes to embed: the original JPEG when possible, otherwise the lightest faithful copy."""
    turned = imaging.upright(img)
    page, icc = imaging.normalized(turned, alpha=False)
    sized = imaging.fit_side(page, max_side)
    untouched = sized is page and turned.size == img.size and img.getexif().get(0x0112, 1) == 1
    if untouched and img.format == "JPEG" and img.mode in ("RGB", "L"):
        return raw, sized.size
    jpeg = imaging.encode(sized, "jpeg", JPEG_Q, icc=icc)
    if img.format in ("PNG", "GIF", "BMP", "TIFF"):
        # Screenshots and line art: lossless is both sharper and smaller.
        png = imaging.encode(sized, "png", JPEG_Q, icc=icc)
        if len(png) <= len(jpeg):
            return png, sized.size
    return jpeg, sized.size


def images_to_pdf(files: Iterable[tuple[str, bytes | Callable[[], bytes]]], max_side: int | None = None,
                  page: str = "image", margin: float = 0) -> bytes:
    """Images -> one PDF, one page each; every page of a multi-page TIFF is kept.

    ``page="a4"`` centres each image on an A4 sheet turned like it; ``margin`` is in points.

    The content may be a function returning the bytes, read only when needed.
    """
    files = list(files or [])
    if not files:
        raise ValueError("Nessuna immagine da convertire")
    if len(files) > MAX_IMAGES_PER_PDF:
        raise ValueError(f"Massimo {MAX_IMAGES_PER_PDF} immagini per PDF (ne sono {len(files)})")
    doc = pymupdf.Document()
    try:
        for name, content in files:
            raw = content() if callable(content) else content
            if not raw:
                raise ValueError("File vuoto")
            try:
                with open_named(raw) as img:
                    frames = imaging.frame_count(img) if img.format == "TIFF" else 1
                    if doc.page_count + frames > MAX_DOC_PAGES:
                        raise UserError("err.pdf_too_many_pages", f"Più di {MAX_DOC_PAGES} pagine",
                                        n=doc.page_count + frames, max=MAX_DOC_PAGES)
                    for index in range(frames):
                        if frames > 1:
                            img.seek(index)
                        dpi = imaging.print_dpi(img)
                        stream, size = _pdf_image(img, raw, max_side)
                        if dpi and max(size) != max(img.size):
                            ratio = max(size) / max(img.size)
                            dpi = (dpi[0] * ratio, dpi[1] * ratio)
                        width, height = _page_size(*size, dpi)
                        if page == "a4":
                            sheet = A4 if height >= width else A4[::-1]
                            leaf = doc.new_page(width=sheet[0], height=sheet[1])
                            leaf.insert_image(leaf.rect + (margin, margin, -margin, -margin), stream=stream)
                        else:
                            leaf = doc.new_page(width=width + 2 * margin, height=height + 2 * margin)
                            leaf.insert_image(leaf.rect + (margin, margin, -margin, -margin),
                                              stream=stream, keep_proportion=False)
            except (OSError, SyntaxError) as e:
                raise UserError("err.image_unreadable_named", f"{name}: immagine non leggibile", name=name) from e
        return doc.tobytes(garbage=3, deflate=True)
    finally:
        doc.close()
