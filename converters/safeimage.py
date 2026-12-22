"""Apertura delle immagini con un elenco chiuso di decoder.

`Image.open` di Pillow riconosce il formato dal contenuto, non dall'estensione:
senza limiti un file chiamato `foto.jpg` può raggiungere uno qualsiasi dei
decoder registrati (FPX, SPIDER, MSP, XBM, EPS...), quelli con la storia di
vulnerabilità più lunga. VersoCon apre solo i formati che dichiara di accettare.
"""
from __future__ import annotations

from PIL import Image

from .errors import UserError

# Tetto esplicito di pixel per immagine. Un PNG da 160 KB può dichiarare 169
# milioni di pixel: Pillow da solo blocca solo oltre ~179 MP e sotto si limita a
# un avviso, quindi la decodifica costa più di 1 GB di RAM. 120 MP coprono le
# foto vere (telefoni da 108 MP, medio formato da 100-102 MP).
MAX_INPUT_PIXELS = 120_000_000
Image.MAX_IMAGE_PIXELS = MAX_INPUT_PIXELS


class ImageTooLargeError(UserError):
    pass

# HEIF esiste solo se pillow-heif è registrato; MPO (foto multi-immagine dei
# telefoni) è servito dal decoder JPEG.
INPUT_FORMATS = ("JPEG", "PNG", "WEBP", "BMP", "TIFF", "GIF", "HEIF")


def allowed_formats() -> tuple[str, ...]:
    Image.init()
    return tuple(f for f in INPUT_FORMATS if f in Image.OPEN)


def open_image(fp) -> Image.Image:
    """Come `Image.open`, ma solo con i decoder dei formati accettati e con un
    tetto di pixel controllato sull'intestazione, prima di decodificare."""
    img = Image.open(fp, formats=allowed_formats())
    width, height = img.size
    if width * height > MAX_INPUT_PIXELS:
        img.close()
        raise ImageTooLargeError(
            "err.image_too_large",
            f"Immagine troppo grande: {width}x{height} pixel (massimo {MAX_INPUT_PIXELS // 1_000_000} milioni)",
            width=width, height=height, max=MAX_INPUT_PIXELS // 1_000_000,
        )
    return img
