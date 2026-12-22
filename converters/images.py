"""Conversione immagini: HEIC/HEIF e formati comuni -> JPEG/PNG/WebP/GIF."""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from . import imaging
from .errors import UserError
from .safeimage import open_image

# HEIC/HEIF è opzionale: se la DLL nativa è bloccata (es. criterio di controllo
# applicazioni di Windows) o manca, l'app deve continuare a funzionare per gli
# altri formati e spiegare l'errore solo quando serve HEIC.
try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIF_AVAILABLE = True
    HEIF_ERROR = ""
except Exception as _heif_err:  # noqa: BLE001
    pillow_heif = None
    HEIF_AVAILABLE = False
    HEIF_ERROR = str(_heif_err)

HEIF_EXT = {".heic", ".heif"}

SUPPORTED_OUT = {"jpeg", "jpg", "png", "webp", "gif"}
ACCEPTED_EXT = {
    ".heic", ".heif", ".jpg", ".jpeg", ".png", ".webp",
    ".bmp", ".tif", ".tiff", ".gif",
}

JPEG_QUALITY = 92
MAX_FRAMES = 500
ORIENTATION_TAG = 0x0112


def is_convertible(filename: str) -> bool:
    return Path(filename).suffix.lower() in ACCEPTED_EXT


def _looks_like_heif(data: bytes) -> bool:
    """Riconosce il contenitore ISO-BMFF con brand HEIC/HEIF dai primi byte."""
    return (len(data) >= 12 and data[4:8] == b"ftyp"
            and data[8:12] in (b"heic", b"heix", b"heif", b"mif1", b"msf1", b"heim", b"heis"))


def _clamp_quality(quality) -> int:
    try:
        q = int(quality)
    except (TypeError, ValueError):
        return JPEG_QUALITY
    return max(1, min(100, q))


def _raw_exif(img: Image.Image) -> bytes:
    exif = img.info.get("exif")
    if exif:
        return bytes(exif)
    try:
        e = img.getexif()
        if e:
            return e.tobytes()
    except Exception:  # noqa: BLE001 - exif is best-effort
        pass
    return b""


def _exif_payload(raw: bytes) -> bytes:
    """EXIF to write back: pixels are already upright, so orientation becomes 1."""
    if not raw:
        return b""
    try:
        exif = Image.Exif()
        exif.load(bytes(raw))
        if exif.get(ORIENTATION_TAG, 1) != 1:
            exif[ORIENTATION_TAG] = 1
            return exif.tobytes()
    except Exception:  # noqa: BLE001 - unreadable EXIF is dropped, never guessed
        return b""
    return bytes(raw)


def _frames(img: Image.Image, max_side) -> tuple[list[Image.Image], list[int], int]:
    """Animation frames with their durations and loop count."""
    total = imaging.frame_count(img)
    if total > MAX_FRAMES:
        raise UserError("err.too_many_frames", f"Animazione con {total} fotogrammi (massimo {MAX_FRAMES})",
                        n=total, max=MAX_FRAMES)

    def number(key: str, default: int) -> int:
        try:
            return int(img.info.get(key, default) or default)
        except (TypeError, ValueError):
            return default

    loop = number("loop", 0)
    frames, durations = [], []
    for index in range(total):
        img.seek(index)
        durations.append(number("duration", 100))
        frame, _ = imaging.normalized(img.copy(), alpha=True)
        frame = imaging.fit_side(frame, max_side)
        frame.info = {}
        frames.append(frame)
    if any(frame.mode == "RGBA" for frame in frames):
        frames = [frame.convert("RGBA") for frame in frames]
        if all(frame.getchannel("A").getextrema()[0] == 255 for frame in frames):
            frames = [frame.convert("RGB") for frame in frames]
    return frames, durations, loop


def _convert_animation(img: Image.Image, out: str, quality: int, max_side) -> bytes:
    """GIF or WebP, still or animated, keeping transparency and timing."""
    if imaging.frame_count(img) == 1:
        img = imaging.upright(img)
    frames, durations, loop = _frames(img, max_side)
    options: dict = {"format": out.upper()}
    if len(frames) > 1:
        options |= {"save_all": True, "append_images": frames[1:], "duration": durations, "loop": loop}
        if out == "gif":
            options["disposal"] = 2 if frames[0].mode == "RGBA" else 1
    if out == "webp":
        options["quality"] = quality
    buf = io.BytesIO()
    frames[0].save(buf, **options)
    return buf.getvalue()


def open_named(data: bytes) -> Image.Image:
    """Open an accepted format or explain in plain words why it cannot be read."""
    try:
        return open_image(io.BytesIO(data))
    except UserError:
        raise
    except Exception as e:
        if _looks_like_heif(data) and not HEIF_AVAILABLE:
            raise UserError("err.heic_missing", "Supporto HEIC non disponibile su questo sistema: "
                            + (HEIF_ERROR or "modulo nativo non caricato")) from e
        if isinstance(e, UnidentifiedImageError):
            raise UserError("err.image_unreadable",
                            "Immagine non leggibile: file danneggiato o formato diverso dal nome") from e
        raise


def convert_pages(
    data: bytes,
    out_format: str,
    quality: int | None = None,
    max_side: int | None = None,
    strip_exif: bool = False,
) -> list[bytes]:
    """Convert an image to 'jpeg'|'png'|'webp'|'gif'; one result per TIFF page.

    Orientation is applied, colour profile, print size and (unless `strip_exif`)
    EXIF data are kept. Transparency survives in PNG, WebP and GIF; in JPEG it is
    composited on white. Animations stay animated in GIF and WebP, other formats
    take the first frame.
    """
    out = output_ext(out_format)
    out = "jpeg" if out == "jpg" else out
    if out not in SUPPORTED_OUT:
        raise ValueError(f"Formato di uscita non supportato: {out_format}")
    q = _clamp_quality(quality)
    try:
        img = open_named(data)
        with img:
            multipage = img.format == "TIFF" and imaging.frame_count(img) > 1
            if out == "gif" and not multipage or out == "webp" and imaging.is_animated(img):
                return [_convert_animation(img, out, q, max_side)]
            results = []
            for index in range(imaging.frame_count(img) if multipage else 1):
                if multipage:
                    img.seek(index)
                exif = b"" if strip_exif else _exif_payload(_raw_exif(img))
                dpi = imaging.print_dpi(img)
                page, icc = imaging.normalized(imaging.upright(img), alpha=out != "jpeg")
                page = imaging.fit_side(page, max_side)
                if out == "gif":
                    page.info = {}
                    page.save(buf := io.BytesIO(), format="GIF")
                    results.append(buf.getvalue())
                else:
                    results.append(imaging.encode(page, out, q, icc=icc, exif=exif, dpi=dpi))
            return results
    except (OSError, SyntaxError) as e:
        raise UserError("err.image_unreadable",
                        "Immagine non leggibile: file danneggiato o formato diverso dal nome") from e


def convert_bytes(
    data: bytes,
    out_format: str,
    quality: int | None = None,
    max_side: int | None = None,
    strip_exif: bool = False,
) -> bytes:
    """First (usually only) result of :func:`convert_pages`."""
    return convert_pages(data, out_format, quality, max_side, strip_exif)[0]


def thumbnail(data: bytes, side: int = 640) -> bytes:
    """Small JPEG for the screen, for the formats a browser cannot open by itself."""
    with open_named(data) as source:
        image, icc = imaging.normalized(imaging.upright(source), alpha=False)
    return imaging.encode(imaging.fit_side(image, side), "jpeg", 82, icc=icc)


def output_ext(out_format: str) -> str:
    return "jpg" if out_format.lower() in ("jpeg", "jpg") else out_format.lower().lstrip(".")


def convert_file(
    src: Path,
    dst_dir: Path,
    out_format: str,
    quality: int | None = None,
    max_side: int | None = None,
    strip_exif: bool = False,
) -> Path:
    data = convert_bytes(
        src.read_bytes(), out_format, quality=quality, max_side=max_side,
        strip_exif=strip_exif,
    )
    dst = dst_dir / (src.stem + "." + output_ext(out_format))
    dst.write_bytes(data)
    return dst
