"""Pixels ready to be saved: upright, with true colours and declared profile.

Shared by every tool that writes images, so a photo keeps the same look
whichever tool it goes through.
"""
from __future__ import annotations

import io

from PIL import Image, ImageCms, ImageOps

# Containers whose extra frames are pages or animation. Phone photos (MPO, HEIC)
# may also carry several frames: those are depth maps or previews, not content.
_ANIMATED = {"GIF", "WEBP", "PNG"}


def frame_count(img: Image.Image) -> int:
    """Frames the user would miss if only the first one was converted."""
    if img.format in _ANIMATED or img.format == "TIFF":
        return max(1, int(getattr(img, "n_frames", 1) or 1))
    return 1


def is_animated(img: Image.Image) -> bool:
    return img.format in _ANIMATED and frame_count(img) > 1


def upright(img: Image.Image) -> Image.Image:
    """Apply the EXIF orientation; a damaged EXIF block is ignored."""
    try:
        turned = ImageOps.exif_transpose(img)
    except Exception:  # noqa: BLE001 - malformed metadata must not stop a conversion
        return img
    turned.format = img.format
    return turned


def has_alpha(img: Image.Image) -> bool:
    return img.mode in ("RGBA", "LA", "PA", "La", "RGBa") or "transparency" in img.info


def _profile_space(icc: bytes | None) -> str:
    if not icc:
        return ""
    try:
        return ImageCms.ImageCmsProfile(io.BytesIO(icc)).profile.xcolor_space.strip()
    except Exception:  # noqa: BLE001 - unusable profile: treated as absent
        return ""


def _cmyk_to_rgb(img: Image.Image, icc: bytes | None) -> Image.Image:
    if _profile_space(icc) == "CMYK":
        try:
            return ImageCms.profileToProfile(
                img, ImageCms.ImageCmsProfile(io.BytesIO(icc)), ImageCms.createProfile("sRGB"),
                renderingIntent=ImageCms.Intent.PERCEPTUAL, outputMode="RGB",
            )
        except ImageCms.PyCMSError:
            pass
    return img.convert("RGB")


def _sixteen_to_eight(img: Image.Image) -> Image.Image:
    """Pillow clips 16-bit greys to white: scale them instead."""
    wide = img.convert("I")
    low, high = wide.getextrema()
    if low >= 0 and high <= 255:
        return wide.convert("L")
    return wide.point(lambda value: value * (1 / 257)).convert("L")


def normalized(img: Image.Image, *, alpha: bool) -> tuple[Image.Image, bytes | None]:
    """Return ``(image, icc)`` with 8-bit L/RGB pixels, or RGBA when `alpha` is allowed.

    Without `alpha`, transparency is composited on white. The profile is returned
    only when it describes the returned pixels.
    """
    icc = img.info.get("icc_profile")
    if img.mode.startswith("I;16") or img.mode == "I":
        img = _sixteen_to_eight(img)
    elif img.mode == "CMYK":
        img, icc = _cmyk_to_rgb(img, icc), None
    elif has_alpha(img):
        img = img.convert("RGBA")
        if not alpha:
            flat = Image.new("RGB", img.size, (255, 255, 255))
            flat.paste(img, mask=img.getchannel("A"))
            img = flat
    elif img.mode in ("1", "LA"):
        img = img.convert("L")
    elif img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    expected = "GRAY" if img.mode == "L" else "RGB"
    return img, icc if _profile_space(icc) == expected else None


def print_dpi(img: Image.Image) -> tuple[float, float] | None:
    """Declared print resolution, when it is believable."""
    dpi = img.info.get("dpi")
    try:
        x, y = float(dpi[0]), float(dpi[1])
    except (TypeError, ValueError, IndexError, ZeroDivisionError):
        return None
    return (x, y) if 50 <= x <= 2400 and 50 <= y <= 2400 else None


def fit_side(img: Image.Image, max_side) -> Image.Image:
    """Shrink so the longest side is at most `max_side` (0/None: unchanged)."""
    try:
        limit = int(max_side or 0)
    except (TypeError, ValueError):
        return img
    longest = max(img.size)
    if limit <= 0 or longest <= limit:
        return img
    scale = limit / longest
    return img.resize(tuple(max(1, round(side * scale)) for side in img.size), Image.Resampling.LANCZOS)


def encode(img: Image.Image, fmt: str, quality: int, *, icc: bytes | None = None,
           exif: bytes = b"", dpi: tuple[float, float] | None = None) -> bytes:
    """Write exactly the metadata passed here: nothing leaks from the source file."""
    clean = img.copy() if img.info else img
    clean.info = {}
    options: dict = {"icc_profile": icc}
    if exif:
        options["exif"] = exif
    if fmt == "jpeg":
        options |= {"quality": quality, "optimize": True}
        if quality >= 90:
            options["subsampling"] = 0  # sharp coloured text and edges
    elif fmt == "webp":
        options |= {"quality": quality, "method": 4}
    elif fmt == "png":
        options["optimize"] = True
    else:
        raise ValueError(f"formato non gestito: {fmt}")
    if dpi and fmt != "webp":
        options["dpi"] = dpi
    buffer = io.BytesIO()
    clean.save(buffer, format=fmt.upper(), **options)
    return buffer.getvalue()
