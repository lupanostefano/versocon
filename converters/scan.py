"""Pulizia scansioni (foto di documenti e PDF scansionati) con OpenCV headless.

Operazioni: raddrizza (deskew), correggi illuminazione/ombre (antishadow),
bianco/nero adattivo, ritaglio prospettico da 4 punti. Il motore è opzionale:
se OpenCV non è importabile ``available()`` è False e le funzioni sollevano
``ScanEngineMissingError`` (l'app parte comunque).
"""
from __future__ import annotations

import io
from pathlib import Path

import pymupdf
from PIL import Image

from . import imaging
from .errors import UserError
from .images import open_named
from .pdfdoc import open_pdf
from .raster import MAX_WORK_PIXELS, fit_zoom
from .report import check_cancelled, report

try:  # motore opzionale: senza OpenCV la funzione «Scansione» resta spenta
    import cv2
    import numpy as np

    _CV_AVAILABLE = True
except Exception:  # noqa: BLE001 - qualunque errore di import = motore assente
    cv2 = None  # type: ignore[assignment]
    np = None  # type: ignore[assignment]
    _CV_AVAILABLE = False

# ── limiti ──
SCAN_IN_EXT = {
    ".heic", ".heif", ".jpg", ".jpeg", ".png", ".webp",
    ".bmp", ".tif", ".tiff", ".gif", ".pdf",
}
MAX_PAGES = 300
MAX_ANGLE = 15.0


class ScanEngineMissingError(Exception):
    """Sollevato quando OpenCV non è importabile in questo processo."""


def available() -> bool:
    """True se il motore OpenCV è importabile (funzione «Scansione» attiva)."""
    return _CV_AVAILABLE


def engine_info() -> dict:
    """Stato del motore per la UI: disponibilità e versione OpenCV."""
    return {"available": bool(_CV_AVAILABLE), "version": cv2.__version__ if _CV_AVAILABLE else None}


def is_scan_input(filename: str) -> bool:
    """True se il file è accettato in input (immagine comune/HEIC o PDF)."""
    return Path(filename).suffix.lower() in SCAN_IN_EXT


def output_ext(fmt: str) -> str:
    """Estensione di output per un formato immagine richiesto (png/jpg)."""
    f = (fmt or "png").lower().lstrip(".")
    if f in ("jpg", "jpeg"):
        return ".jpg"
    if f == "png":
        return ".png"
    raise ValueError(f"formato immagine non supportato: {fmt}")


def _require() -> None:
    if not _CV_AVAILABLE:
        raise ScanEngineMissingError("OpenCV (opencv-python-headless) non disponibile")


def _gray(bgr):
    """Canale di luminanza di un'immagine BGR (no-op se già a un canale)."""
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr


def decode_image(data: bytes):
    """Decodifica un'immagine applicando l'EXIF (HEIC incluso) → array BGR."""
    _require()
    try:
        with open_named(data) as im:
            rgb = imaging.normalized(imaging.upright(im), alpha=False)[0].convert("RGB")
    except (OSError, SyntaxError) as e:
        raise UserError("err.image_unreadable", "Immagine non leggibile") from e
    return cv2.cvtColor(np.asarray(rgb), cv2.COLOR_RGB2BGR)


def _is_bilevel(image) -> bool:
    """Solo nero e bianco puri: basta un bit per punto."""
    histogram = cv2.calcHist([_gray(image)], [0], None, [256], [0, 256])
    return int(histogram[0][0] + histogram[255][0]) == image.shape[0] * image.shape[1]


def encode_image(bgr, fmt: str = "png", quality: int = 85) -> bytes:
    """Codifica un'array BGR in PNG (1 bit se è bianco/nero) o JPEG."""
    _require()
    if output_ext(fmt) == ".jpg":
        ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), max(1, min(100, int(quality)))])
        if not ok:
            raise ValueError("codifica immagine non riuscita")
        return buf.tobytes()
    if _is_bilevel(bgr):
        image = Image.fromarray(_gray(bgr)).convert("1", dither=Image.Dither.NONE)
    else:
        image = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB) if bgr.ndim == 3 else bgr)
    image.save(buffer := io.BytesIO(), "PNG", optimize=image.mode == "1")
    return buffer.getvalue()


def parse_corners(raw) -> list[list[float]] | None:
    """Valida 4 punti [x,y] in percentuale 0–100 (ordine TL,TR,BR,BL); None se vuoto."""
    if raw in (None, ""):
        return None
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        raise ValueError("servono 4 punti [x,y] in percentuale")
    out: list[list[float]] = []
    for p in raw:
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            raise ValueError("ogni punto deve essere [x,y]")
        try:
            x, y = float(p[0]), float(p[1])
        except (TypeError, ValueError) as e:
            raise ValueError("coordinate non numeriche") from e
        if not (0.0 <= x <= 100.0 and 0.0 <= y <= 100.0):
            raise ValueError("coordinate fuori dall'intervallo 0–100")
        out.append([x, y])
    return out


def estimate_skew(bgr, max_angle: float = MAX_ANGLE) -> float:
    """Inclinazione del contenuto in gradi: rotazione di correzione da applicare.

    Prova gli angoli e tiene quello in cui le righe si separano meglio (somme per
    riga più contrastate): funziona anche con macchie, timbri e bordi. Ritorna
    0.0 se non c'è abbastanza testo o se nessun angolo migliora davvero.
    """
    _require()
    gray = _gray(bgr)
    scale = 900.0 / max(gray.shape[:2])
    if scale < 1:
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    ink = cv2.adaptiveThreshold(gray, 1, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 12)
    if int(ink.sum()) < 60:
        return 0.0
    h, w = ink.shape
    ink = ink.astype(np.float32)

    def contrast(angle: float) -> float:
        matrix = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle, 1.0)
        rows = cv2.warpAffine(ink, matrix, (w, h), flags=cv2.INTER_LINEAR).sum(axis=1)
        return float((np.diff(rows) ** 2).sum())

    flat = contrast(0.0)
    best = max(np.arange(-max_angle, max_angle + 0.5, 1.0), key=contrast)
    for step in (0.25, 0.05):
        best = max((best + step * k for k in range(-4, 5)), key=contrast)
    best = float(max(-max_angle, min(max_angle, best)))
    if abs(best) < 0.1 or contrast(best) < flat * 1.04:
        return 0.0
    return best


def deskew(bgr, max_angle: float = MAX_ANGLE):
    """Raddrizza l'immagine; ritorna ``(immagine, angolo applicato)``."""
    _require()
    ang = estimate_skew(bgr, max_angle)
    if ang == 0.0:
        return bgr, 0.0
    h, w = bgr.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), ang, 1.0)
    # Gli angoli scoperti prendono il colore della carta, non un bianco che stona.
    paper = np.percentile(bgr.reshape(h * w, -1)[:: max(1, h * w // 50_000)], 80, axis=0)
    border = tuple(float(v) for v in paper) if bgr.ndim == 3 else float(paper[0])
    out = cv2.warpAffine(
        bgr, m, (w, h), flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT, borderValue=border,
    )
    return out, ang


def remove_shadow(bgr):
    """Normalizza l'illuminazione: divide per lo sfondo stimato (ombre/alone)."""
    _require()
    h, w = bgr.shape[:2]
    k = max(15, (min(h, w) // 25) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    bg = cv2.morphologyEx(bgr, cv2.MORPH_CLOSE, kernel)
    bg = cv2.max(bg, 1)
    return cv2.divide(bgr, bg, scale=255)


def binarize(bgr, block_size: int = 0, c: int = 10):
    """Bianco/nero adattivo (soglia gaussiana): testo nero su sfondo bianco."""
    _require()
    h, w = bgr.shape[:2]
    gray = cv2.medianBlur(_gray(bgr), 3)
    block = block_size or max(15, (min(h, w) // 40) | 1)
    block = max(15, min(255, block | 1))
    out = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, block, c
    )
    return cv2.cvtColor(out, cv2.COLOR_GRAY2BGR) if bgr.ndim == 3 else out


def crop_perspective(bgr, corners):
    """Ritaglio prospettico: ``corners`` = 4 punti % (TL,TR,BR,BL) → rettangolo."""
    _require()
    pts = parse_corners(corners)
    if pts is None:
        return bgr
    h, w = bgr.shape[:2]
    src = np.float32([[x * w / 100.0, y * h / 100.0] for x, y in pts])
    if abs(cv2.contourArea(src)) < 0.005 * w * h:
        raise UserError("err.crop_small", "area di ritaglio troppo piccola")
    tw = max(np.linalg.norm(src[1] - src[0]), np.linalg.norm(src[2] - src[3]))
    th = max(np.linalg.norm(src[3] - src[0]), np.linalg.norm(src[2] - src[1]))
    if tw < 50 or th < 50:
        raise UserError("err.crop_small", "ritaglio troppo piccolo")
    dst = np.float32([[0, 0], [tw - 1, 0], [tw - 1, th - 1], [0, th - 1]])
    m = cv2.getPerspectiveTransform(src, dst)
    return cv2.warpPerspective(bgr, m, (int(round(tw)), int(round(th))))


def _pipeline(bgr, *, deskew_enabled, antishadow_enabled, binarize_enabled, corners):
    """Applica in ordine: ritaglio → raddrizza → antishadow → bianco/nero."""
    if corners is not None:
        bgr = crop_perspective(bgr, corners)
    if deskew_enabled:
        bgr, _ = deskew(bgr)
    if antishadow_enabled:
        bgr = remove_shadow(bgr)
    if binarize_enabled:
        bgr = binarize(bgr)
    return bgr


def clean_bytes(
    data: bytes,
    *,
    deskew: bool = True,
    antishadow: bool = False,
    binarize: bool = False,
    corners=None,
    fmt: str = "png",
    quality: int = 85,
    cancel=None,
) -> bytes:
    """Pulisce un'immagine (EXIF/HEIC inclusi) e la ricodifica in PNG o JPEG."""
    _require()
    check_cancelled(cancel)
    img = decode_image(data)
    out = _pipeline(
        img,
        deskew_enabled=deskew,
        antishadow_enabled=antishadow,
        binarize_enabled=binarize,
        corners=corners,
    )
    return encode_image(out, fmt, quality)


def _page_dpi(page, wanted: int) -> float:
    """La risoluzione vera della scansione: oltre si aggiunge solo peso."""
    area = abs(page.rect.width * page.rect.height)
    for info in page.get_image_info():
        box = pymupdf.Rect(info["bbox"])
        if area and box.width > 1 and box.height > 1 and box.get_area() > 0.7 * area:
            real = max(info["width"], info["height"]) * 72 / max(box.width, box.height)
            return max(72.0, min(float(wanted), real))
    return float(wanted)


def clean_pdf(
    data: bytes,
    *,
    deskew: bool = True,
    antishadow: bool = False,
    binarize: bool = False,
    corners=None,
    dpi: int = 200,
    quality: int = 82,
    progress=None,
    cancel=None,
) -> bytes:
    """Pulisce un PDF scansionato: ogni pagina è rasterizzata, pulita e ricomposta.

    Le pagine restano della stessa dimensione e il testo diventa un'immagine.
    Bianco/nero a 1 bit, il resto in JPEG: il risultato pesa come una scansione
    normale. ``corners`` (percentuali) si applica a ogni pagina.
    ``progress``/``cancel`` opzionali: avanzamento e annullo tra le pagine.
    """
    _require()
    src = open_pdf(data, max_pages=MAX_PAGES)
    try:
        report(progress, 0, src.page_count, "pages")
        out = pymupdf.open()
        try:
            for i, page in enumerate(src):
                check_cancelled(cancel)
                zoom = max(0.5, min(8.0, _page_dpi(page, dpi or 200) / 72.0))
                z = fit_zoom(page.rect.width, page.rect.height, zoom, MAX_WORK_PIXELS)
                pix = page.get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False, colorspace=pymupdf.csRGB)
                arr = np.frombuffer(pix.samples, dtype=np.uint8)
                arr = arr.reshape(pix.height, pix.stride)[:, : pix.width * 3]
                bgr = cv2.cvtColor(arr.reshape(pix.height, pix.width, 3), cv2.COLOR_RGB2BGR)
                bgr = _pipeline(
                    bgr,
                    deskew_enabled=deskew,
                    antishadow_enabled=antishadow,
                    binarize_enabled=binarize,
                    corners=corners,
                )
                new = out.new_page(width=page.rect.width, height=page.rect.height)
                fmt = "png" if _is_bilevel(bgr) else "jpg"
                new.insert_image(new.rect, stream=encode_image(bgr, fmt, quality), keep_proportion=corners is not None)
                report(progress, i + 1, src.page_count, "pages")
            out.set_metadata({k: v for k, v in (src.metadata or {}).items() if v and k in ("title", "author", "subject", "keywords")})
            out.set_toc(src.get_toc())
            return out.tobytes(garbage=3, deflate=True)
        finally:
            out.close()
    finally:
        src.close()
