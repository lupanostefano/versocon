"""PDF → testo: estrazione nativa (pymupdf) + OCR opzionale (Tesseract).

Tesseract è **incluso nel pacchetto** (nella build PyInstaller/MSIX): l'app lo
cerca prima nel bundle (`engines.bundled_dirs()`), poi sul sistema. Se il
componente incluso manca o è danneggiato l'app funziona comunque (solo testo
nativo) e lo segnala: non serve — e non viene chiesto — installare nulla a
parte. Zero dipendenze online, tutto locale e offline.

Le immagini passano via stdin e gli output via stdout. Le lingue incluse
sono risolte dal processo figlio con un percorso relativo, anche quando
VersoCon è installato in una cartella Windows con caratteri Unicode.
"""
from __future__ import annotations

import csv
import io
import os
import re
import subprocess
import threading
from pathlib import Path

import pymupdf
from PIL import Image, ImageOps

from . import engines
from .proc import NO_WINDOW

MAX_PAGES = 500
OCR_MIN_SIDE = 300
OCR_MAX_SIDE = 6000
OCR_DPI = 200
OCR_MIN_CONF = 30  # confidenza minima Tesseract (0-100) per il layer invisibile
DEFAULT_OCR_LANG = "ita"
FALLBACK_LANGS = ["eng", "ita"]


def _resolve_tesseract_cmd() -> str | None:
    """Restituisce il percorso assoluto del binary Tesseract, se esiste.

    Ordine: (1) $TESSERACT_CMD; (2) ricerca condivisa `engines` (PATH, WinGet
    Links/Packages, Chocolatey, Scoop, cartelle comuni).
    """
    if os.environ.get("TESSERACT_CMD"):
        v = os.environ["TESSERACT_CMD"]
        if os.path.exists(v):
            return str(Path(v).resolve())
    return engines.find_binary(("tesseract", "tesseract.exe"))


class OcrEngineMissingError(Exception):
    """L'utente ha richiesto OCR ma il componente OCR incluso non è utilizzabile."""

    def __init__(self, lang: str = "eng"):
        super().__init__(
            "Motore OCR non disponibile: il componente OCR incluso risulta "
            f"mancante o danneggiato (lingue richieste: ['{lang}']). "
            "Reinstalla l'app per ripristinarlo."
        )


_TESS_CACHE: str | None = None
_TESS_RESOLVED = False
_PROBE: dict | None = None
_PROBE_LOCK = threading.RLock()


def _get_tesseract_cmd() -> str | None:
    """Risolvi il binario una sola volta, fino al prossimo ricontrollo."""
    global _TESS_CACHE, _TESS_RESOLVED
    with _PROBE_LOCK:
        if not _TESS_RESOLVED:
            _TESS_CACHE = _resolve_tesseract_cmd()
            _TESS_RESOLVED = True
        return _TESS_CACHE


def _run_tesseract(tess: str, *args: str, image: bytes | None = None) -> subprocess.CompletedProcess:
    directory = Path(tess).parent
    options = {}
    if Path(tess).is_absolute() and (directory / "tessdata").is_dir():
        # Il binario Windows usa un percorso multibyte per le lingue.
        # "tessdata" evita di affidargli i caratteri Unicode della directory padre.
        options = {"cwd": directory, "env": {**os.environ, "TESSDATA_PREFIX": "tessdata"}}
    return subprocess.run(
        [tess, *args], input=image, capture_output=True,
        timeout=120 if image is not None else 20, **options, **NO_WINDOW,
    )


def _tesseract_probe() -> dict:
    """Versione e lingue di Tesseract, lette una volta sola per processo."""
    global _PROBE
    with _PROBE_LOCK:
        if _PROBE is None:
            version, langs = None, []
            tess = _get_tesseract_cmd()
            if tess:
                try:
                    check = _run_tesseract(tess, "--version")
                    banner = (check.stdout + check.stderr).decode("utf-8", "replace")
                    match = re.search(r"tesseract\s+v?(\d+(?:\.\d+)*)", banner, re.I)
                    version = match.group(1) if match and not check.returncode else None
                    if version:
                        check = _run_tesseract(tess, "--list-langs")
                        if not check.returncode:
                            langs = list(dict.fromkeys(
                                line for line in check.stdout.decode("utf-8", "replace").splitlines()
                                if re.fullmatch(r"[\w/.-]+", line)
                            ))
                except (OSError, subprocess.SubprocessError):
                    pass
            _PROBE = {"version": version, "languages": langs}
        return _PROBE


def ocr_enabled() -> bool:
    """True se Tesseract risponde e ha almeno una delle lingue usate (eng/ita)."""
    info = _tesseract_probe()
    return bool(info["version"]) and bool(set(info["languages"]) & set(FALLBACK_LANGS))


def ocr_info() -> dict:
    """Stato OCR per /api/config e CLI: { available, version, languages }."""
    info = _tesseract_probe()
    return {"available": bool(info["version"] and info["languages"]),
            "version": info["version"], "languages": list(info["languages"])}


def reset_ocr_cache() -> None:
    """Dimentica percorso, versione e lingue di Tesseract (bottone «Ricontrolla»)."""
    global _TESS_CACHE, _TESS_RESOLVED, _PROBE
    with _PROBE_LOCK:
        _TESS_CACHE = None
        _TESS_RESOLVED = False
        _PROBE = None


def _render_pixmap(doc: "pymupdf.Document", page_no: int, dpi: int) -> bytes:
    """Renderizza una pagina in PNG (RGB, senza alpha). Ritorna i bytes PNG."""
    page = doc[page_no]
    zoom = dpi / 72.0
    mat = pymupdf.Matrix(zoom, zoom)
    pix = page.get_pixmap(matrix=mat, alpha=False, colorspace=pymupdf.csRGB)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _clamp_dpi(dpi: int | None) -> int:
    if dpi is None:
        return 150
    try:
        v = int(dpi)
    except (TypeError, ValueError):
        return 150
    return max(50, min(600, v))


def _same_row(a: dict, b: dict) -> bool:
    """La riga `b` prosegue la riga `a`: testo orizzontale, stessa linea, subito a destra."""
    (ax0, ay0, ax1, ay1), (bx0, by0, bx1, by1) = a["bbox"], b["bbox"]
    horizontal = all(abs(ln["dir"][0] - 1) < 1e-3 and abs(ln["dir"][1]) < 1e-3 for ln in (a, b))
    overlap = min(ay1, by1) - max(ay0, by0)
    return horizontal and overlap > 0.5 * min(ay1 - ay0, by1 - by0) and bx0 >= ax1 - 1


def _native_text(page: "pymupdf.Page") -> str:
    """Testo nativo di una pagina, con le righe spezzate ricomposte.

    Nei PDF con testo giustificato ogni parola può essere scritta da sola e
    get_text("text") la mette su una riga a sé ("ricerca,\\nla\\nmetrica…").
    Qui le righe dello stesso blocco che stanno sulla stessa linea, una dopo
    l'altra da sinistra a destra, vengono riunite; ordine e caratteri restano
    quelli di get_text("text").
    """
    rows: list[str] = []
    for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
        if block.get("type") != 0:
            continue
        prev, row = None, ""
        for line in block["lines"]:
            text = "".join(span["text"] for span in line["spans"])
            if prev is not None and _same_row(prev, line):
                gap = line["bbox"][0] - prev["bbox"][2]
                height = line["bbox"][3] - line["bbox"][1]
                if gap > 0.15 * height and not row.endswith((" ", "\t")) and not text.startswith((" ", "\t")):
                    row += " "
                row += text
            else:
                if prev is not None:
                    rows.append(row)
                row = text
            prev = line
        if prev is not None:
            rows.append(row)
    return "".join(r + "\n" for r in rows)


def page_texts(data: bytes, max_pages: int | None = None) -> list[str]:
    """Estrae il testo nativo da ogni pagina del PDF.
    Ritorna una lista di stringhe (una per pagina).
    Lancio ValueError se il PDF non è valido o vuoto.
    """
    if not data:
        raise ValueError("PDF vuoto")
    try:
        doc = pymupdf.Document(stream=data, filetype="pdf")
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"PDF non valido: {e}")
    try:
        n = doc.page_count
        if max_pages and n > max_pages:
            raise ValueError(f"PDF con {n} pagine (max {max_pages} supportate)")
        return [_native_text(page) for page in doc]
    finally:
        doc.close()


def _page_png(doc: "pymupdf.Document", page_no: int, dpi: int) -> bytes:
    """Renderizza una pagina di un doc già aperto in PNG (RGB), scalata per OCR."""
    raw = _render_pixmap(doc, page_no, dpi)
    img = Image.open(io.BytesIO(raw))
    if min(img.size) < OCR_MIN_SIDE:
        s = OCR_MIN_SIDE / min(img.size)
        img = img.resize((round(img.width * s), round(img.height * s)), Image.LANCZOS)
    elif max(img.size) > OCR_MAX_SIDE:
        s = OCR_MAX_SIDE / max(img.size)
        img = img.resize((round(img.width * s), round(img.height * s)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def page_image_png(data: bytes, page_no: int, dpi: int | None = None) -> bytes:
    """Renderizza la pagina indicata in PNG per OCR. Ritorna i bytes PNG."""
    dpi = _clamp_dpi(dpi)
    try:
        doc = pymupdf.Document(stream=data, filetype="pdf")
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"PDF non valido: {e}")
    try:
        if page_no < 0 or page_no >= doc.page_count:
            raise ValueError(f"Pagina {page_no} fuori range")
        return _page_png(doc, page_no, dpi)
    finally:
        doc.close()


def _require_tesseract(lang: str) -> str:
    tess = _get_tesseract_cmd()
    if not tess:
        raise OcrEngineMissingError(lang)
    return tess


def _recognize(tess: str, image: bytes, lang: str, output: str) -> bytes:
    args = ("stdin", "stdout", "-l", lang)
    if output != "txt":
        args += (output,)
    try:
        result = _run_tesseract(tess, *args, image=image)
    except (OSError, subprocess.SubprocessError) as error:
        raise OcrEngineMissingError(lang) from error
    if result.returncode:
        stderr = result.stderr.decode("utf-8", "replace")
        if "traineddata" in stderr or "Failed loading language" in stderr:
            raise ValueError(f"Lingua OCR non disponibile: {lang}")
        raise OcrEngineMissingError(lang)
    return result.stdout


def ocr_image_bytes(img: bytes, lang: str = "eng") -> str:
    """Riconosci il testo di una pagina già rasterizzata in PNG."""
    return _recognize(_require_tesseract(lang), img, lang, "txt").decode("utf-8")


def extract_text(
    data: bytes,
    mode: str = "auto",
    lang: str = "it",
    ocr_dpi: int = 200,
) -> list[str]:
    """Orchestrazione: ritorna una lista di `str` una per pagina.
    mode ∈ {"auto", "on", "off"} (default "auto").
    - auto: testo nativo per ogni pagina; se una pagina è vuota → OCR.
    - on:   OCR su OGNI pagina (sovrascrive il testo nativo, se c'è).
    - off:  solo testo nativo (mai OCR).
    Lancia OcrEngineMissingError se si tenta OCR senza motore.
    Lancia ValueError su PDF vuoto/invalido.
    """
    if mode not in ("auto", "on", "off"):
        raise ValueError(f"Modalità OCR non valida: {mode!r}")
    if not data:
        raise ValueError("PDF vuoto")
    try:
        doc = pymupdf.Document(stream=data, filetype="pdf")
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"PDF non valido: {e}")
    dpi = _clamp_dpi(ocr_dpi)
    try:
        n = doc.page_count
        if n > MAX_PAGES:
            raise ValueError(f"PDF con {n} pagine (max {MAX_PAGES} supportate)")
        out: list[str] = []
        for i in range(n):
            txt = _native_text(doc[i])
            use_ocr = mode == "on" or (mode == "auto" and not txt.strip())
            if use_ocr:
                txt = ocr_image_bytes(_page_png(doc, i, dpi), lang=lang)
            out.append(txt)
        return out
    finally:
        doc.close()


# --------------------------------------------------------------------------
# OCR su immagini e PDF ricercabile (layer di testo invisibile)
# --------------------------------------------------------------------------
def _open_image(img: bytes) -> Image.Image:
    """Apre un file immagine (bytes) applicando l'orientamento EXIF."""
    try:
        return ImageOps.exif_transpose(Image.open(io.BytesIO(img)))
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"Immagine non valida: {e}") from e


def _image_png(img: bytes) -> bytes:
    with _open_image(img) as im:
        if "A" in im.getbands() or "transparency" in im.info:
            rgba = im.convert("RGBA")
            clean = Image.new("RGB", rgba.size, "white")
            clean.paste(rgba, mask=rgba.getchannel("A"))
        else:
            clean = im.convert("RGB")
        with io.BytesIO() as data:
            options = {"dpi": im.info["dpi"]} if im.info.get("dpi") else {}
            clean.save(data, format="PNG", **options)
            return data.getvalue()


def ocr_image_file(img: bytes, lang: str = "it") -> str:
    """OCR di un file immagine (foto/scansione) → testo; rispetta l'EXIF."""
    tess = _require_tesseract(lang)
    return _recognize(tess, _image_png(img), lang, "txt").decode("utf-8")


def image_to_searchable_pdf(img: bytes, lang: str = "it") -> bytes:
    """OCR di un'immagine → PDF con l'immagine e un layer di testo invisibile."""
    tess = _require_tesseract(lang)
    return _recognize(tess, _image_png(img), lang, "pdf")


def _page_ocr_layer(page: "pymupdf.Page", tess: str, lang: str, dpi: int) -> int:
    """OCR della pagina renderizzata e inserimento di righe di testo invisibile."""
    raw = _render_pixmap(doc=page.parent, page_no=page.number, dpi=dpi)
    with Image.open(io.BytesIO(raw)) as img:
        sx = page.rect.width / img.width
        sy = page.rect.height / img.height
    tsv = _recognize(tess, raw, lang, "tsv").decode("utf-8")
    lines: dict[tuple[int, int, int], list[tuple[int, int, int, int, str]]] = {}
    for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        word = (row["text"] or "").strip()
        if row["level"] != "5" or not word or float(row["conf"]) < OCR_MIN_CONF:
            continue
        key = (int(row["block_num"]), int(row["par_num"]), int(row["line_num"]))
        lines.setdefault(key, []).append(
            (int(row["left"]), int(row["top"]), int(row["width"]), int(row["height"]), word)
        )
    count = 0
    for words in lines.values():
        words.sort(key=lambda w: w[0])
        left = min(w[0] for w in words)
        top = min(w[1] for w in words)
        height = max(w[3] for w in words)
        size = max(4.0, min(200.0, height * sy * 0.85))
        baseline = top * sy + height * sy * 0.8
        page.insert_text((left * sx, baseline), " ".join(w[4] for w in words),
                         fontsize=size, fontname="helv", render_mode=3)
        count += len(words)
    return count


def searchable_pdf(
    data: bytes,
    lang: str = "it",
    dpi: int | None = None,
    pages=None,
) -> bytes:
    """Rende ricercabile un PDF scansionato: sovrappone un layer di testo
    INVISIBILE al contenuto originale (che non viene modificato).

    - `pages=None` → solo le pagine senza testo nativo (auto).
    - `pages=[...]` (1-based) → esattamente quelle pagine.
    Richiede Tesseract (OcrEngineMissingError se assente)."""
    tess = _require_tesseract(lang)
    if not data:
        raise ValueError("PDF vuoto")
    try:
        doc = pymupdf.Document(stream=data, filetype="pdf")
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"PDF non valido: {e}")
    try:
        n = doc.page_count
        if n > MAX_PAGES:
            raise ValueError(f"PDF con {n} pagine (max {MAX_PAGES} supportate)")
        dpi_c = _clamp_dpi(dpi)
        target = set(int(p) for p in pages) if pages else None
        if target:
            bad = sorted(p for p in target if p < 1 or p > n)
            if bad:
                raise ValueError(f"Pagine fuori range: {bad} (attese 1..{n})")
        for i in range(n):
            if target is not None:
                if (i + 1) not in target:
                    continue
            elif _native_text(doc[i]).strip():
                continue
            _page_ocr_layer(doc[i], tess, lang, dpi_c)
        buf = io.BytesIO()
        doc.save(buf, garbage=3, deflate=True)
        return buf.getvalue()
    finally:
        doc.close()
