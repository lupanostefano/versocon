"""Compressione file: immagini (target size o qualità) e PDF (3 livelli)."""
from __future__ import annotations

from pathlib import Path

from PIL import Image

from . import imaging
from .errors import UserError
from .images import open_named
from .pdfdoc import open_pdf

# ── limiti comuni ──
MAX_BYTES = 100 * 1024 * 1024
IMAGE_IN_EXT = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif"}
IMAGE_OUT = ("jpeg", "webp", "png")
PDF_LEVELS = ("low", "medium", "high")


def image_is_compressible(filename: str) -> bool:
    return Path(filename).suffix.lower() in IMAGE_IN_EXT


def compress_image(
    data: bytes,
    out_format: str = "jpeg",
    quality: int | None = None,
    max_side: int | None = None,
    target_bytes: int | None = None,
) -> tuple[bytes, dict]:
    """Comprime un'immagine; ritorna (byte_output, metadata).

    Con ``target_bytes`` cerca la qualità più alta che rispetta il peso e, prima
    di scendere sotto una qualità decente, riduce le dimensioni. Altrimenti usa
    ``quality`` (default 80). Se il risultato non è più leggero e nulla è stato
    chiesto di cambiare, torna il file originale.
    """
    fmt = (out_format or "jpeg").lower().lstrip(".")
    if fmt == "jpg":
        fmt = "jpeg"
    if fmt not in IMAGE_OUT:
        raise ValueError(f"Formato di uscita non supportato: {out_format}")
    if not data:
        raise ValueError("File immagine vuoto")
    if len(data) > MAX_BYTES:
        raise ValueError("Immagine oltre il limite di 100 MB")

    try:
        with open_named(data) as source:
            kept = source.format == fmt.upper() and source.getexif().get(0x0112, 1) == 1
            original = source.size
            image, icc = imaging.normalized(imaging.upright(source), alpha=fmt != "jpeg")
    except (OSError, SyntaxError) as e:
        raise UserError("err.image_unreadable", "Immagine non leggibile") from e
    image = imaging.fit_side(image, max_side)
    kept = kept and image.size == original

    def encoded(picture, q: int) -> bytes:
        if fmt == "png" and q < 100:
            return _small_png(picture, icc)
        return imaging.encode(picture, fmt, q, icc=icc)

    if target_bytes and target_bytes > 0:
        if kept and len(data) <= target_bytes:
            out, q = data, None
        else:
            out, image, q = _reach(image, encoded, target_bytes, fmt)
        extra = {"target": target_bytes, "reached_target": len(out) <= target_bytes}
    else:
        q = max(1, min(100, quality or 80))
        out, extra = encoded(image, q), {}
        if kept and len(out) >= len(data):
            out = data
    return out, {"width": image.width, "height": image.height, "format": fmt,
                 "size": len(out), "quality": q, **extra}


def _small_png(image, icc) -> bytes:
    """PNG a 256 colori con dithering quando conviene, altrimenti senza perdita."""
    exact = imaging.encode(image, "png", 100, icc=icc)
    method = Image.Quantize.FASTOCTREE if image.mode == "RGBA" else Image.Quantize.MEDIANCUT
    palette = image.quantize(256, method=method, dither=Image.Dither.FLOYDSTEINBERG)
    small = imaging.encode(palette, "png", 100, icc=icc)
    # Una differenza piccola non vale la perdita di sfumature.
    return small if len(small) < len(exact) * 0.8 else exact


def _reach(image, encoded, target: int, fmt: str):
    """(byte, immagine, qualità) entro `target` byte, o il più leggero possibile."""
    floor = 100 if fmt == "png" else 45
    current = image
    for _ in range(12):
        lightest = encoded(current, 99 if fmt == "png" else floor)
        if len(lightest) <= target:
            if fmt == "png":
                return lightest, current, None
            best, low, high = (lightest, floor), floor + 1, 95
            while low <= high:
                middle = (low + high) // 2
                attempt = encoded(current, middle)
                if len(attempt) <= target:
                    best, low = (attempt, middle), middle + 1
                else:
                    high = middle - 1
            return best[0], current, best[1]
        if max(current.size) <= 16:
            break
        # Il peso segue circa l'area: si salta vicino alla misura giusta.
        ratio = max(0.25, min(0.9, (target / len(lightest)) ** 0.5))
        current = imaging.fit_side(image, max(16, int(max(current.size) * ratio)))
    return lightest, current, None if fmt == "png" else floor


# Livello -> (soglia dpi, dpi finali, qualità JPEG) delle immagini. Sopra la soglia
# l'occhio non vede la differenza sullo schermo; "low" non tocca le immagini.
_PDF_IMAGES = {"medium": (190, 150, 78), "high": (125, 100, 60)}


def compress_pdf(data: bytes, level: str = "medium") -> tuple[bytes, dict]:
    """Comprime un PDF; ritorna (byte_output, metadata).

    low    → stessa qualità: toglie doppioni e ricomprime la struttura
    medium → in più riduce le immagini a 150 dpi e i font ai caratteri usati
    high   → come medium, immagini a 100 dpi

    Testo, segnalibri, link e moduli restano. Se non si guadagna nulla torna il
    file originale: comprimere non deve mai appesantire.
    """
    lvl = (level or "medium").lower()
    if lvl not in PDF_LEVELS:
        raise ValueError(f"Livello non valido: {level!r} (attesi: low, medium, high)")
    if len(data) > MAX_BYTES:
        raise ValueError("PDF oltre il limite di 100 MB")
    with open_pdf(data) as doc:
        pages = doc.page_count
        if lvl in _PDF_IMAGES:
            threshold, target, quality = _PDF_IMAGES[lvl]
            # Il bianco e nero (fax, scansioni 1 bit) è già minimo e in JPEG peggiora.
            doc.rewrite_images(dpi_threshold=threshold, dpi_target=target, quality=quality, bitonal=False)
            doc.subset_fonts()
        out = doc.tobytes(garbage=4, deflate=True, deflate_images=True, deflate_fonts=True, use_objstms=1)
    if len(out) >= len(data):
        out = data
    return out, {"pages": pages, "size": len(out), "level": lvl}
