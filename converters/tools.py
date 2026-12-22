"""Strumenti batch: unione (merge) PDF, estrazione pagine (split), rinomina."""
from __future__ import annotations

import re
from pathlib import Path

import pymupdf

from .errors import UserError
from .pdfdoc import keep_pages, open_pdf, save_pdf
from .pdfedit import parse_pages

MAX_DOC_BYTES = 100 * 1024 * 1024
MAX_PDF_FILES = 40
MAX_SPLIT_PAGES = 100

_INVALID_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


class SplitRangeError(UserError):
    """Intervallo di pagine non valido per lo split."""


def _check_pdf(raw: bytes, label: str) -> None:
    if not raw:
        raise ValueError(f"{label}: file vuoto")
    if len(raw) > MAX_DOC_BYTES:
        raise ValueError(f"{label}: oltre il limite di 100 MB")


def pdf_page_count(data: bytes) -> int:
    """Numero di pagine di un PDF in memoria."""
    with open_pdf(data) as doc:
        return int(doc.page_count)


def _is_pdf(filename: str) -> bool:
    return Path(filename).suffix.lower() == ".pdf"


def merge_pdfs(pdfs: list[tuple[str, bytes]]) -> bytes:
    """Unisce N PDF nell'ordine dato in un unico documento.

    Ogni file diventa un segnalibro con sotto i propri; titolo e autore restano
    quelli del primo documento.
    """
    if not isinstance(pdfs, (list, tuple)) or not pdfs:
        raise ValueError("Nessun PDF da unire")
    if len(pdfs) > MAX_PDF_FILES:
        raise ValueError(f"Massimo {MAX_PDF_FILES} PDF per fusione (ne sono {len(pdfs)})")
    out = pymupdf.Document()
    outline: list[list] = []
    try:
        for i, (name, raw) in enumerate(pdfs):
            if not _is_pdf(name):
                raise ValueError(f"{name}: atteso un file .pdf")
            _check_pdf(raw, name)
            try:
                src = open_pdf(raw)
            except UserError as e:
                raise UserError("err.named", f"{name}: {e}", name=name, reason=e) from e
            with src:
                if src.page_count == 0:
                    raise ValueError(f"{name}: PDF senza pagine")
                first = out.page_count
                if i == 0:
                    metadata = src.metadata
                outline.append([1, Path(name).stem, first + 1])
                outline += [[level + 1, title, first + max(1, page)]
                            for level, title, page in src.get_toc(simple=True)]
                out.insert_pdf(src)
        out.set_toc(outline)
        out.set_metadata({key: value for key, value in (metadata or {}).items()
                          if value and key in ("title", "author", "subject", "keywords", "creator")})
        return out.tobytes(garbage=3, deflate=True)
    finally:
        out.close()


def split_pages(data: bytes, pages: str = "", *, separate: bool = False) -> tuple[list[tuple[str, bytes]], int, int]:
    """Estrae le pagine scritte come "1-3, 7" in un PDF, o in uno per pagina.

    Ritorna ([(etichetta, bytes)], pagine estratte, pagine del sorgente). Titolo,
    segnalibri e collegamenti delle pagine tenute restano.
    """
    with open_pdf(data) as doc:
        total = int(doc.page_count)
        wanted = list(dict.fromkeys(parse_pages(pages, total)))
    if separate and len(wanted) > MAX_SPLIT_PAGES:
        raise UserError("err.split_too_many", f"Massimo {MAX_SPLIT_PAGES} file separati", max=MAX_SPLIT_PAGES)
    parts = []
    for group in ([[p] for p in wanted] if separate else [wanted]):
        with open_pdf(data) as doc:
            if group != list(range(1, total + 1)):
                keep_pages(doc, [p - 1 for p in group])
            parts.append((_pages_label(group), save_pdf(doc)))
    return parts, len(wanted), total


def _pages_label(pages: list[int]) -> str:
    """[1, 2, 3, 7] -> "1-3_7", utilizzabile in un nome di file."""
    runs: list[list[int]] = []
    for page in pages:
        if runs and page == runs[-1][-1] + 1:
            runs[-1].append(page)
        else:
            runs.append([page])
    label = "_".join(f"{run[0]}-{run[-1]}" if len(run) > 1 else str(run[0]) for run in runs)
    return label if len(label) <= 40 else f"{pages[0]}-{pages[-1]}"


def split_pdf(data: bytes, start: int = 1, end: int | None = None) -> tuple[bytes, int, int]:
    """Estrae le pagine [start, end] (1-based, incluse) in un nuovo PDF."""
    total = pdf_page_count(data)
    lo = 1 if start is None else int(start)
    hi = total if end is None else int(end)
    if not 1 <= lo <= hi <= total:
        raise SplitRangeError("err.page_range", f"intervallo {lo}-{hi} fuori dalle {total} pagine",
                              page=hi if hi > total or hi < 1 else lo, n=total)
    parts, count, total = split_pages(data, f"{lo}-{hi}")
    return parts[0][1], count, total


def _clean_name(s: str) -> str:
    s = _INVALID_CHARS.sub(" ", s).strip()
    s = re.sub(r"\s+", " ", s)
    return s or "file"


def rename_preview(
    names: list[str],
    mode: str = "prefix",
    value: str = "",
    start: int = 1,
    step: int = 1,
    sep: str = "-",
    replace: str = "",
) -> list[str]:
    """Calcola i nuovi nomi (mantenendo estensione) per un batch di file.

    Modalità:
      - prefix  : valore + nome          -> "foto_01.jpg"
      - suffix  : nome + valore          -> "vacation_01.jpg"
      - find    : sostituisce `value` con `replace` (vuoto: lo toglie)
      - number  : base[-]N con N da `start`, passo `step`  -> "base-1.jpg"
    """
    if not isinstance(names, (list, tuple)):
        raise ValueError("Nessun file da rinominare")
    if mode not in ("prefix", "suffix", "find", "number"):
        raise ValueError(f"Modalità di rinomina non valida: {mode}")
    value = value or ""
    if mode != "find":
        value = value.strip()
    try:
        start = int(start) if start is not None else 1
    except (TypeError, ValueError):
        start = 1
    try:
        step = int(step) if step is not None else 1
    except (TypeError, ValueError):
        step = 1
    if step == 0:
        step = 1
    sep = "" if sep is None else sep

    n = len(names)
    last_num = start + (n - 1) * step
    pad = max(1, len(str(abs(last_num)))) if n else 1

    out: list[str] = []
    taken: set[str] = set()
    for i, name in enumerate(names):
        p = Path(name)
        stem = p.stem
        ext = p.suffix
        k = start + i * step
        if mode == "prefix":
            new = f"{value}{stem}"
        elif mode == "suffix":
            new = f"{stem}{value}"
        elif mode == "find":
            new = stem.replace(value, replace or "") if value else stem
        else:  # number
            base = value if value else "file"
            new = f"{base}{sep}{str(k).zfill(pad)}"
        # Windows non distingue le maiuscole: due nomi uguali si coprirebbero.
        base = _clean_name(new)
        final, copy = base + ext, 1
        while final.casefold() in taken:
            copy += 1
            final = f"{base} ({copy}){ext}"
        taken.add(final.casefold())
        out.append(final)
    return out
