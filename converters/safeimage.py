"""Apertura delle immagini con un elenco chiuso di decoder.

`Image.open` di Pillow riconosce il formato dal contenuto, non dall'estensione:
senza limiti un file chiamato `foto.jpg` può raggiungere uno qualsiasi dei
decoder registrati (FPX, SPIDER, MSP, XBM, EPS...), quelli con la storia di
vulnerabilità più lunga. VersoCon apre solo i formati che dichiara di accettare.
"""
from __future__ import annotations

from PIL import Image

# HEIF esiste solo se pillow-heif è registrato; MPO (foto multi-immagine dei
# telefoni) è servito dal decoder JPEG.
INPUT_FORMATS = ("JPEG", "PNG", "WEBP", "BMP", "TIFF", "GIF", "HEIF")


def allowed_formats() -> tuple[str, ...]:
    Image.init()
    return tuple(f for f in INPUT_FORMATS if f in Image.OPEN)


def open_image(fp) -> Image.Image:
    """Come `Image.open`, ma solo con i decoder dei formati accettati."""
    return Image.open(fp, formats=allowed_formats())
