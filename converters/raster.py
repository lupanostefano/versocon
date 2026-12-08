"""Tetto ai pixel di ogni rasterizzazione di pagine PDF.

Un PDF di poche centinaia di byte può dichiarare pagine enormi (MuPDF accetta
anche oltre i 200 pollici della specifica): moltiplicate per il DPI richiesto
diventano miliardi di pixel e gigabyte di RAM. Ogni `get_pixmap` sulle pagine
caricate dall'utente passa da `fit_zoom`, che riduce lo zoom quanto basta per
restare sotto il tetto; le pagine normali non cambiano.
"""
from __future__ import annotations

import math

# ~300 MB in RGB: A2 a 500 dpi, A3 a 600 dpi restano invariati.
MAX_RASTER_PIXELS = 100_000_000
# Pipeline che duplicano il raster più volte (OpenCV, OCR): ~120 MB in RGB.
MAX_WORK_PIXELS = 40_000_000


def raster_pixels(width: float, height: float, zoom: float) -> int:
    """Pixel del pixmap per un rettangolo `width`×`height` punti a `zoom`.

    MuPDF arrotonda il rettangolo per eccesso: si conta un pixel in più per
    lato, così la stima è un limite superiore e non un'approssimazione."""
    return (math.ceil(width * zoom) + 1) * (math.ceil(height * zoom) + 1)


def fit_zoom(width: float, height: float, zoom: float, max_pixels: int = MAX_RASTER_PIXELS) -> float:
    """Lo zoom più vicino a `zoom` il cui pixmap non supera `max_pixels`."""
    w, h, z = abs(float(width)), abs(float(height)), float(zoom)
    if not (math.isfinite(w) and math.isfinite(h) and math.isfinite(z)) or z <= 0:
        raise ValueError("dimensioni di pagina non valide")
    if raster_pixels(w, h, z) <= max_pixels:
        return z
    z = math.sqrt(max_pixels / (w * h)) if w and h else z
    while z > 0 and raster_pixels(w, h, z) > max_pixels:
        z *= 0.99
    return z
