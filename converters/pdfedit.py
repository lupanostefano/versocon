"""Editor PDF: azioni su file PDF tramite pymupdf (già dipendenza).

Tutte le funzioni prendono `bytes` del PDF in ingresso e ritornano `bytes`
del PDF modificato. Le pagine sono INDICIZZATE A PARTIRE DA 1 (come l'utente
le vede in un PDF reader).

Azioni:
- reorder_pages(data, order)          → riordina/sposta pagine
- delete_pages(data, pages)           → elimina pagine
- rotate_pages(data, pages, angle)    → ruota pagine (0/90/180/270, cumulativo)
- watermark_text(data, text, ...)      → watermark di testo su tutte le pagine
- add_signature(data, img, page, ...) → firma in immagine su una pagina

Editor v2 (annotazioni e operazioni documento):
- annotate_text(...)                  → evidenzia/sottolinea/barrato/ondulato su testo cercato
- add_note(...)                       → nota a fumetto
- add_ink(...)                        → tratti a penna libera (percentuali pagina)
- add_stamp(...)                      → timbro di testo ruotabile
- add_text(...)                       → testo libero
- redact(...)                         → redazione vera (testo cercato o rettangoli)
- find_replace(...)                   → trova&sostituisci con stile originale
- number_pages(...)                   → numerazione/Bates
- header_footer(...)                  → intestazione/piè di pagina ({page}/{pages}/{date})
- insert_blank_page(...)              → inserisci pagine bianche
- extract_pages(...)                  → estrai pagine in un nuovo PDF
- form_fields(...) / fill_form(...)   → elenca e compila campi modulo

Sicurezza:
- is_protected(data)                  → True se il PDF richiede una password
- protect(data, pw, ...)              → cifra in AES-256 (password apertura/modifica)
- unprotect(data, pw)                 → rimuove la password (no-op se non protetto)

Anteprima:
- render_page_png(data, page, dpi)    → PNG di una pagina (anteprima live, nessun file scritto)

Zero dipendenze nuove (solo pymupdf). Erri in modo esplicito con ValueError
su input non validi (PDF vuoto/invalido, pagina fuori range, angolo non valido).
"""
from __future__ import annotations

import io
import hashlib
from difflib import SequenceMatcher
import math
import re
import secrets
from pathlib import Path

import pymupdf
from PIL import Image

from .errors import UserError
from .pdfdoc import keep_pages, open_pdf, save_pdf
from .pdftext import Face, face_for
from .redaction import redact_document, remove_text, still_visible
from .safeimage import open_image

MAX_PAGES = 500
MAX_IMAGE_BYTES = 20 * 1024 * 1024  # 20 MB per immagine (firma)
MAX_PREVIEW_PIXELS = 40_000_000  # tetto di sicurezza per il rendering anteprima
_PREVIEW_DPI_MIN, _PREVIEW_DPI_MAX = 30, 300
_ROT_VALUES = {0, 90, 180, 270}
_WATERMARK_CORNERS = {"tl", "tr", "bl", "br", "center"}


def _open(data: bytes, allow_locked: bool = False) -> "pymupdf.Document":
    return open_pdf(data, max_pages=MAX_PAGES, allow_locked=allow_locked)


def _save(doc: "pymupdf.Document") -> bytes:
    return save_pdf(doc)


_REVIEW_ANNOTATIONS = {"Text", "FreeText", "Line", "Square", "Circle", "Polygon",
                       "PolyLine", "Highlight", "Underline", "Squiggly", "StrikeOut",
                       "Stamp", "Caret", "Ink", "Popup"}


class CleanupEncryptedError(ValueError):
    """The cleanup workflow requires a previously unlocked PDF."""


def _check_cleanup_document(doc: "pymupdf.Document") -> None:
    # Owner-only encryption may still report needs_pass=False.
    if doc.needs_pass or doc.xref_get_key(-1, "Encrypt")[0] != "null":
        raise CleanupEncryptedError()
    if not doc.is_pdf or not doc.page_count:
        raise ValueError("PDF non valido")


def _annotation_category(annot: "pymupdf.Annot") -> str | None:
    kind, name = annot.type[:2]
    if kind == pymupdf.PDF_ANNOT_FILE_ATTACHMENT:
        return "attachments"
    if name in _REVIEW_ANNOTATIONS:
        return "annotations"
    return None


def _cleanup_inventory(doc: "pymupdf.Document") -> dict[str, int]:
    info = doc.xref_get_key(-1, "Info")[0] != "null"
    counts = {
        "metadata": int(info) + int(bool(doc.xref_xml_metadata())),
        "attachments": doc.embfile_count(),
        "annotations": 0,
    }
    for page in doc:
        for annot in page.annots():
            category = _annotation_category(annot)
            if category:
                counts[category] += 1
    return counts


def inspect_cleanup(data: bytes) -> dict[str, int]:
    """Count document Info/XMP, named/page attachments and review annotations."""
    with _open(data, allow_locked=True) as doc:
        _check_cleanup_document(doc)
        return _cleanup_inventory(doc)


def _comparison_pages(data: bytes, side: str) -> list[tuple[str, str]]:
    with _open(data, allow_locked=True) as doc:
        if doc.needs_pass or doc.xref_get_key(-1, "Encrypt")[0] != "null":
            raise PasswordError()
        if not doc.page_count:
            raise ValueError("PDF non valido")
        pages = []
        for i, page in enumerate(doc):
            text = page.get_text(sort=True).strip()
            normalized = " ".join(text.split())
            # Pages without searchable text cannot be matched reliably.
            key = hashlib.sha256(normalized.encode()).hexdigest() if normalized else f"{side}:{i}"
            pages.append((key, text[:4000]))
        return pages


def _align_changed_pages(short, long, short_start, short_end, long_start, long_end):
    words = [set(page[1].casefold().split()) for page in long[long_start:long_end]]
    cursor = long_start
    for i in range(short_start, short_end):
        source = set(short[i][1].casefold().split())
        last = long_end - (short_end - i)
        best = max(range(cursor, last + 1), key=lambda j: len(source & words[j - long_start]))
        for j in range(cursor, best):
            yield None, j
        yield i, best
        cursor = best + 1
    for j in range(cursor, long_end):
        yield None, j


def compare_text(original: bytes, revised: bytes) -> dict:
    """Align identical text pages and pair remaining pages in document order."""
    old = _comparison_pages(original, "old")
    new = _comparison_pages(revised, "new")
    rows = []
    matcher = SequenceMatcher(None, [p[0] for p in old], [p[0] for p in new], autojunk=False)
    for kind, a, b, c, d in matcher.get_opcodes():
        if kind == "equal":
            continue
        if b - a <= d - c:
            pairs = _align_changed_pages(old, new, a, b, c, d)
        else:
            pairs = ((left, right) for right, left in _align_changed_pages(new, old, c, d, a, b))
        for left, right in pairs:
            before = old[left][1] if left is not None else ""
            after = new[right][1] if right is not None else ""
            if left is None:
                status = "added"
            elif right is None:
                status = "removed"
            else:
                status = "changed" if before and after else "unassessed"
            rows.append({"status": status, "old_page": None if left is None else left + 1,
                         "new_page": None if right is None else right + 1,
                         "before": before, "after": after})
    return {"old_pages": len(old), "new_pages": len(new), "changes": rows}


def cleanup_hidden_data(data: bytes, *, metadata: bool, attachments: bool, annotations: bool) -> bytes:
    """Remove the selected categories from a fully rewritten PDF copy."""
    selected = {"metadata": metadata, "attachments": attachments, "annotations": annotations}
    if not any(selected.values()):
        raise ValueError("Seleziona almeno una categoria")
    with _open(data, allow_locked=True) as doc:
        _check_cleanup_document(doc)
        if metadata:
            doc.xref_set_key(-1, "Info", "null")
            doc.del_xml_metadata()
        if attachments:
            for index in reversed(range(doc.embfile_count())):
                doc.embfile_del(index)
        if attachments or annotations:
            for page in doc:
                annot = page.first_annot
                while annot:
                    if selected.get(_annotation_category(annot), False):
                        annot = page.delete_annot(annot)
                    else:
                        annot = annot.next
        # A full save with garbage collection drops the detached PDF objects.
        out = _save(doc)
    counts = inspect_cleanup(out)
    if any(selected[category] and count for category, count in counts.items()):
        raise RuntimeError("Selected PDF data remains after cleanup")
    return out


def page_count(data: bytes) -> int:
    """Numero di pagine di `data` (validazione inclusa)."""
    doc = _open(data)
    n = doc.page_count
    doc.close()
    return n


def render_page_png(
    data: bytes, page: int = 1, dpi: int = 110, password: str = ""
) -> tuple[bytes, int, int]:
    """Rende una pagina del PDF come PNG (anteprima live, nessun file scritto).

    Ritorna `(png, pagina_usata, pagine_totali)`. `page` (1-based) è limitata
    all'ultima pagina; `dpi` ∈ [30, 300] e viene ridotto se la pagina supera
    `MAX_PREVIEW_PIXELS`. `password` serve per i PDF cifrati (es. risultato di
    `protect`)."""
    doc = _open(data, allow_locked=True)
    try:
        p = int(page)
    except (TypeError, ValueError):
        raise ValueError(f"page non valido: {page!r} (attesi interi 1..N)")
    try:
        d = int(dpi)
    except (TypeError, ValueError):
        raise ValueError(f"dpi non valido: {dpi!r} (attesi {_PREVIEW_DPI_MIN}..{_PREVIEW_DPI_MAX})")
    if d < _PREVIEW_DPI_MIN or d > _PREVIEW_DPI_MAX:
        raise ValueError(f"dpi fuori range: {d} (attesi {_PREVIEW_DPI_MIN}..{_PREVIEW_DPI_MAX})")
    try:
        if doc.needs_pass and not doc.authenticate(password or ""):
            raise ValueError("PDF protetto: password mancante o errata")
        n = doc.page_count
        used = max(1, min(p, n))
        pg = doc[used - 1]
        w_pt, h_pt = pg.rect.width, pg.rect.height
        scale = d / 72.0
        if w_pt and h_pt and w_pt * h_pt * scale * scale > MAX_PREVIEW_PIXELS:
            scale = (MAX_PREVIEW_PIXELS / (w_pt * h_pt)) ** 0.5
            # il pixmap arrotonda per eccesso: stringi finché il prodotto
            # delle dimensioni intere rientra nel tetto (garanzia, non stima)
            while math.ceil(w_pt * scale) * math.ceil(h_pt * scale) > MAX_PREVIEW_PIXELS:
                scale *= 0.995
        pix = pg.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        return pix.tobytes("png"), used, n
    finally:
        doc.close()


def _norm_page(page: int, n: int, field: str = "page") -> int:
    try:
        p = int(page)
    except (TypeError, ValueError):
        raise ValueError(f"{field} non valido: {page!r} (attesi interi 1..{n})")
    if p < 1 or p > n:
        raise UserError("err.page_range", f"{field} fuori range: {p} (attesi 1..{n})", page=p, n=n)
    return p


def parse_pages(text: str, n: int) -> list[int]:
    """Pages as people write them: "1-3, 7, 12-" -> [1, 2, 3, 7, 12, ..., n] (1-based)."""
    text = (text or "").strip()
    if text.lower() in ("", "tutte", "all", "*"):
        return list(range(1, n + 1))
    out: list[int] = []
    for part in filter(None, re.split(r"[,;\s]+", re.sub(r"\s*[-–—]\s*", "-", text))):
        match = re.fullmatch(r"(\d*)(-?)(\d*)", part)
        if not match or not (match[1] or match[3]):
            raise UserError("err.pages_syntax", f"Pagine non valide: {part!r}", text=part)
        first = int(match[1] or 1)
        last = int(match[3] or n) if match[2] else first
        for number in (first, last):
            _norm_page(number, n, "pages")
        out += range(first, last + 1) if first <= last else range(first, last - 1, -1)
    return out


def _norm_list(pages, n: int, field: str = "pages") -> list[int]:
    """Normalizza una lista di numeri pagina 1-based in una lista 0-based."""
    if isinstance(pages, int):
        pages = [pages]
    out: list[int] = []
    for p in pages:
        try:
            ip = int(p)
        except (TypeError, ValueError):
            raise ValueError(f"{field} contiene un valore non valido: {p!r}")
        if ip < 1 or ip > n:
            raise UserError("err.page_range", f"{field} contiene {ip} fuori range (attesi 1..{n})", page=ip, n=n)
        out.append(ip - 1)
    return out


def reorder_pages(data: bytes, order: list[int]) -> bytes:
    """Riordina le pagine. `order` = permutazione 1-based delle N pagine,
    nella NUOVA sequenza. Esempio per 3 pagine: [3,1,2] → pagina3, pagina1, pagina2."""
    doc = _open(data)
    n = doc.page_count
    if not isinstance(order, (list, tuple)):
        raise ValueError("order deve essere una lista di numeri pagina 1..N")
    try:
        norm_order = [int(p) for p in order]
    except (TypeError, ValueError):
        raise ValueError(f"order contiene un valore non valido: {order!r}")
    if sorted(norm_order) != list(range(1, n + 1)):
        raise UserError("err.order_incomplete", f"order deve essere una permutazione di 1..{n} (ricevuto {order})", n=n)
    keep_pages(doc, [p - 1 for p in norm_order])
    return _save(doc)


def delete_pages(data: bytes, pages) -> bytes:
    """Elimina le pagine indicate (1-based). `pages` int o lista di int."""
    doc = _open(data)
    n = doc.page_count
    to_delete = set(_norm_list(pages, n))
    if not to_delete:
        return data
    if len(to_delete) >= n:
        raise UserError("err.delete_all", "Non puoi eliminare tutte le pagine del PDF")
    keep_pages(doc, [i for i in range(n) if i not in to_delete])
    return _save(doc)


def rotate_pages(data: bytes, pages, angle: int = 90) -> bytes:
    """Ruota le pagine indicate (1-based) di `angle` gradi (0/90/180/270, CW).
    `pages` int o lista di int; angle è cumulativo rispetto alla rotazione attuale."""
    doc = _open(data)
    try:
        a = int(angle)
    except (TypeError, ValueError):
        raise ValueError(f"Rotazione non valida: {angle!r} (attesi 0/90/180/270)")
    if a not in _ROT_VALUES:
        raise ValueError(f"Rotazione non valida: {angle} (permesse 0/90/180/270)")
    if a == 0:
        return data
    n = doc.page_count
    targets = set(_norm_list(pages, n))
    for i in range(n):
        if i in targets:
            page = doc[i]
            page.set_rotation((page.rotation + a) % 360)
    out = _save(doc)
    return out


def watermark_text(
    data: bytes,
    text: str,
    corner: str = "br",
    font_size: int = 48,
    opacity: float = 0.2,
    color=(0.4, 0.4, 0.4),
    rotate: int = 0,
) -> bytes:
    """Applica un watermark di testo su OGNI pagina.
    corner ∈ {tl,tr,bl,br,center}; font_size pt; opacity 0..1; rotate ∈ {0,90,180,−90}.
    Se il testo non entra nella pagina, la dimensione viene ridotta per farlo entrare."""
    if not (text or "").strip():
        raise UserError("err.text_empty", "Testo watermark vuoto")
    if corner not in _WATERMARK_CORNERS:
        raise ValueError(f"Angolo watermark non valido: {corner!r}")
    if int(rotate) not in {0, 90, 180, -90}:
        raise ValueError(f"Rotation watermark: {rotate!r} non supportata (attesi 0/90/180/−90)")
    op = max(0.0, min(1.0, float(opacity)))
    fs = max(8, min(240, int(font_size)))
    face = face_for(text)
    doc = _open(data)
    for i in range(doc.page_count):
        page = doc[i]
        _derotate_page(page)
        r = page.rect
        fs2 = fs * (r.width / 595.0) if r.width else fs  # scala con larghezza
        fs2 = max(10.0, min(300.0, fs2))
        line = text
        # posiziona il testo
        w = page.rect.width
        h = page.rect.height
        margin = fs2 * 0.6
        rot = int(rotate)
        # Larghezza VERA del testo (Helvetica): la vecchia stima len*fs*0.5
        # sottostimava e i testi lunghi uscivano dalla pagina, troncati.
        avail = max(10.0, (h if rot in (90, -90) else w) - 2 * margin)
        est = face.length(line, fs2)
        if est > avail:
            fs2 = max(6.0, fs2 * avail / est)
            margin = fs2 * 0.6
            est = face.length(line, fs2)
        # Estensioni misurate attorno alla baseline (Helvetica, insert_text):
        # ascende ~1.075*fs, discende ~0.3*fs. In pymupdf y cresce verso il
        # basso: gli angoli ``t*`` stanno in alto, ``b*`` in basso. Con `rotate`
        # il testo cresce in direzioni diverse; le baseline sono calcolate per
        # tenere il box dei glifi dentro la pagina.
        top = corner in ("tl", "tr")
        left = corner in ("tl", "bl")
        center = corner == "center"
        asc, dsc = 1.075 * fs2, 0.3 * fs2
        if rot == 0:
            x0 = (w - est) / 2 if center else (margin if left else w - margin - est)
            if center:
                y0 = (h + asc - dsc) / 2
            else:
                y0 = margin + asc if top else h - margin - dsc
        elif rot == 180:
            x0 = (w + est) / 2 if center else (margin + est if left else w - margin)
            if center:
                y0 = (h - asc + dsc) / 2
            else:
                y0 = margin + dsc if top else h - margin - asc
        elif rot == 90:  # cresce verso l'alto, i glifi stanno a sinistra
            x0 = (w + asc - dsc) / 2 if center else (
                margin + asc if left else w - margin - dsc)
            if center:
                y0 = (h + est) / 2
            else:
                y0 = margin + est if top else h - margin
        else:  # -90: cresce verso il basso, i glifi stanno a destra
            x0 = (w + dsc - asc) / 2 if center else (
                margin + dsc if left else w - margin - asc)
            if center:
                y0 = (h - est) / 2
            else:
                y0 = margin if top else h - margin - est
        page.insert_text(
            pymupdf.Point(x0, y0),
            line,
            fontname=face.install(page),
            fontsize=fs2,
            color=color,
            fill_opacity=op,
            rotate=rot,
            overlay=True,
        )
    return _save(doc)


def add_signature(
    data: bytes,
    signature_image: bytes,
    page: int = 1,
    corner: str = "bl",
    width: float = 2.0,
) -> bytes:
    """Aggiunge una firma in immagine su una pagina (1-based).
    `width` = larghezza in POLLCI della firma (default 2in); corner ∈ angoli."""
    if not signature_image:
        raise UserError("err.signature_empty", "Immagine firma vuota")
    if len(signature_image) > MAX_IMAGE_BYTES:
        raise UserError("err.signature_big", "Immagine firma supera i 20 MB")
    # normalizza in PNG se serve (PIL)
    try:
        im = open_image(io.BytesIO(signature_image))
        im.load()
    except Exception as e:  # noqa: BLE001
        raise UserError("err.image_unreadable", f"Immagine firma non valida: {e}") from e
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGBA")
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    png = buf.getvalue()
    if corner not in _WATERMARK_CORNERS:
        raise ValueError(f"Posizione firma non valida: {corner!r}")
    doc = _open(data)
    n = doc.page_count
    p = _norm_page(page, n, "page")
    pg = doc[p - 1]
    _derotate_page(pg)
    r = pg.rect
    w_in = max(0.3, min(20.0, float(width)))
    w_pt = w_in * 72
    aspect = im.height / im.width if im.width else 1
    h_pt = w_pt * aspect
    margin = 24
    if corner == "tl":
        rect = pymupdf.Rect(margin, margin, margin + w_pt, margin + h_pt)
    elif corner == "tr":
        rect = pymupdf.Rect(r.width - w_pt - margin, margin, r.width - margin, margin + h_pt)
    elif corner == "bl":
        rect = pymupdf.Rect(margin, r.height - h_pt - margin, margin + w_pt, r.height - margin)
    elif corner == "br":
        rect = pymupdf.Rect(r.width - w_pt - margin, r.height - h_pt - margin, r.width - margin, r.height - margin)
    else:  # center
        cx, cy = (r.width - w_pt) / 2, (r.height - h_pt) / 2
        rect = pymupdf.Rect(cx, cy, cx + w_pt, cy + h_pt)
    pg.insert_image(rect, stream=png, keep_proportion=True)
    return _save(doc)


def _clamp(v: float, lo: float, hi: float) -> float:
    v = float(v)
    return max(lo, min(hi, v))


def _derotate_page(page: "pymupdf.Page") -> None:
    """Materializza /Rotate nel contenuto della pagina (aspetto invariato).

    PyMuPDF posiziona i nuovi oggetti nel sistema non ruotato, mentre
    ``page.rect`` è il rettangolo visualizzato: su una pagina con /Rotate i
    contenuti aggiunti (testo, immagini, annotazioni, redazioni) sbordano dal
    mediabox o finiscono nell'angolo sbagliato. Azzerare /Rotate fondendolo nel
    contenuto rende i due sistemi coincidenti."""
    if page.rotation:
        page.remove_rotation()


def _to_rgba(image: bytes) -> Image.Image:
    """Normalizza `image` in RGBA validato (solleva ValueError se non è immagine)."""
    if not image:
        raise UserError("err.signature_empty", "Immagine firma vuota")
    if len(image) > MAX_IMAGE_BYTES:
        raise UserError("err.signature_big", "Immagine firma supera i 20 MB")
    try:
        im = open_image(io.BytesIO(image))
        im.load()
    except Exception as e:  # noqa: BLE001
        raise UserError("err.image_unreadable", f"Immagine firma non valida: {e}") from e
    if im.mode != "RGBA":
        im = im.convert("RGBA")
    return im


def place_signature(
    data: bytes,
    image: bytes,
    page: int = 1,
    x_pct: float = 50.0,
    y_pct: float = 85.0,
    width_pct: float = 30.0,
    rotation: float = 0.0,
    opacity: float = 100.0,
) -> bytes:
    """Posiziona liberamente la `image` (PNG) su una pagina del PDF.

    - `x_pct` / `y_pct`: centro della firma in % (50,50 = centro pagina; y cresce verso il basso).
    - `width_pct`: larghezza in % della larghezza pagina (la altezza segue l'aspetto).
    - `rotation`: grado (0-359), applicata alla firma.
    - `opacity`: 0-100 (burrata nell'alpha del PNG → trasparenza uniforme).
    """
    im = _to_rgba(image)
    opacity = _clamp(opacity, 0, 100)
    rotation = float(int(rotation)) % 360.0
    x_pct = _clamp(x_pct, 0, 100)
    y_pct = _clamp(y_pct, 0, 100)
    width_pct = _clamp(width_pct, 1, 100)

    if opacity < 100:
        a = im.getchannel("A").point(lambda p: int(p * opacity / 100))
        im.putalpha(a)
    if rotation:
        # rotazione anti-oraria con canvas espansa; mantengo trasparenza del bordo
        im = im.rotate(rotation, resample=Image.BICUBIC, expand=True, fillcolor=(0, 0, 0, 0))

    buf = io.BytesIO()
    im.save(buf, format="PNG")
    png = buf.getvalue()

    doc = _open(data)
    n = doc.page_count
    p = _norm_page(page, n, "page")
    pg = doc[p - 1]
    _derotate_page(pg)
    r = pg.rect
    w_pt = r.width * width_pct / 100.0
    aspect = im.height / im.width if im.width else 1
    h_pt = w_pt * aspect
    cx = r.width * x_pct / 100.0
    cy = r.height * y_pct / 100.0
    rect = pymupdf.Rect(cx - w_pt / 2, cy - h_pt / 2, cx + w_pt / 2, cy + h_pt / 2)
    pg.insert_image(rect, stream=png, keep_proportion=True)
    return _save(doc)


# ---------------------------------------------------------------------------
# Editor v2 — annotazioni, testo, redazione, testo cercato, pagine, moduli
# ---------------------------------------------------------------------------
_ANNOT_KINDS = {"highlight", "underline", "strikeout", "squiggly"}
_ANNOT_DEFAULT_COLOR = {
    "highlight": "#ffd400",
    "underline": "#e2382c",
    "strikeout": "#e2382c",
    "squiggly": "#e2382c",
}
_NOTE_ICONS = {"Note", "Comment", "Help", "Insert", "Key", "Star"}
_BASE14 = {
    "helv", "heit", "hebo", "hebi", "cour", "coit", "cobo", "cobi",
    "tiro", "tiit", "tibo", "tibi", "symb", "zadb",
}
_POS_ALIGN = {
    "tl": (0.0, "top"), "tc": (0.5, "top"), "tr": (1.0, "top"),
    "bl": (0.0, "bottom"), "bc": (0.5, "bottom"), "br": (1.0, "bottom"),
}


def _rgb(value, field: str = "colore") -> tuple[float, float, float]:
    """Converte '#rgb'/'#rrggbb' (o triple 0..1) in tupla RGB 0..1 validata."""
    if isinstance(value, (tuple, list)) and len(value) == 3:
        vals = [float(v) for v in value]
        if all(0.0 <= v <= 1.0 for v in vals):
            return vals[0], vals[1], vals[2]
        return tuple(max(0, min(255, int(v))) / 255 for v in vals)  # type: ignore[return-value]
    s = str(value or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        raise ValueError(f"{field} non valido: {value!r} (atteso #rrggbb)")
    try:
        n = int(s, 16)
    except ValueError:
        raise ValueError(f"{field} non valido: {value!r} (atteso #rrggbb)")
    return ((n >> 16) & 255) / 255.0, ((n >> 8) & 255) / 255.0, (n & 255) / 255.0


def _point_pct(page: "pymupdf.Page", x_pct: float, y_pct: float) -> "pymupdf.Point":
    """Punto in % (origine alto-sinistra, come in UI) → coordinate PyMuPDF."""
    r = page.rect
    return pymupdf.Point(
        _clamp(x_pct, 0, 100) / 100.0 * r.width,
        _clamp(y_pct, 0, 100) / 100.0 * r.height,
    )


def _rect_pct(page: "pymupdf.Page", x_pct: float, y_pct: float,
              w_pct: float, h_pct: float) -> "pymupdf.Rect":
    """Rettangolo in % pagina (x,y = alto-sinistra, come in UI) → Rect."""
    r = page.rect
    x = _clamp(x_pct, 0, 100) / 100.0 * r.width
    y = _clamp(y_pct, 0, 100) / 100.0 * r.height
    w = _clamp(w_pct, 0.5, 100) / 100.0 * r.width
    h = _clamp(h_pct, 0.5, 100) / 100.0 * r.height
    return pymupdf.Rect(x, y, min(r.width, x + w), min(r.height, y + h))


def _base14(fontname: str) -> str:
    """Mappa il nome font di uno span (es. Helvetica-Bold) su un base14 pymupdf."""
    f = (fontname or "").lower()
    if f in _BASE14:
        return f
    bold = "bold" in f
    italic = "italic" in f or "oblique" in f
    if "mono" in f or "courier" in f:
        return "cobi" if bold and italic else "cobo" if bold else "coit" if italic else "cour"
    if "times" in f or "serif" in f or "tiro" in f or "georgia" in f:
        return "tibi" if bold and italic else "tibo" if bold else "tiit" if italic else "tiro"
    return "hebi" if bold and italic else "hebo" if bold else "heit" if italic else "helv"


def _style_at(page: "pymupdf.Page", rect: "pymupdf.Rect"):
    """(font base14, size, colore RGB, origine baseline, direzione, font originale) dello span."""
    fallback = ("helv", 11.0, (0.0, 0.0, 0.0), pymupdf.Point(rect.x0, rect.y1), (1.0, 0.0), "")
    try:
        info = page.get_text("dict")
    except Exception:  # noqa: BLE001
        return fallback
    center = pymupdf.Point((rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2)
    for block in info.get("blocks", []):
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                bbox = pymupdf.Rect(span.get("bbox", (0, 0, 0, 0)))
                if bbox.contains(center) or bbox.intersects(rect):
                    c = int(span.get("color", 0))
                    origin = span.get("origin") or (rect.x0, rect.y1)
                    direction = tuple(line.get("dir") or (1.0, 0.0))
                    return (
                        _base14(span.get("font", "")),
                        max(4.0, min(200.0, float(span.get("size", 11)))),
                        (((c >> 16) & 255) / 255.0, ((c >> 8) & 255) / 255.0, (c & 255) / 255.0),
                        pymupdf.Point(origin),
                        (float(direction[0]), float(direction[1])),
                        str(span.get("font", "")),
                    )
    return fallback


def _match_origin(rect: "pymupdf.Rect", span_origin: "pymupdf.Point",
                  direction: tuple[float, float]) -> "pymupdf.Point":
    """Origine del match: coordinata lungo la scrittura dal rettangolo trovato,
    coordinata perpendicolare (baseline) dallo span.

    Serve perché una span può contenere più parole: l'origine della span è
    l'inizio della riga, non della parola cercata.
    """
    dx, dy = (direction or (1.0, 0.0))[:2]
    if abs(dx) >= abs(dy):
        return pymupdf.Point(rect.x0 if dx >= 0 else rect.x1, span_origin.y)
    return pymupdf.Point(span_origin.x, rect.y1 if dy < 0 else rect.y0)


def _rotate_for(direction: tuple[float, float]) -> int:
    """Rotazione CCW (0/90/180/270) da usare in `insert_text` per la direzione data."""
    dx, dy = (direction or (1.0, 0.0))[:2]
    if abs(dx) >= abs(dy):
        return 0 if dx >= 0 else 180
    return 90 if dy < 0 else 270


def _original_face(page: "pymupdf.Page", span_font: str, text: str) -> Face | None:
    """The document's own font, when it contains every character of `text`."""
    for xref, ext, _kind, base, _name, _enc in page.get_fonts():
        if base.split("+")[-1] != span_font.split("+")[-1] or ext not in ("ttf", "otf", "cff"):
            continue
        try:
            buffer = page.parent.extract_font(xref)[3]
            font = pymupdf.Font(fontbuffer=buffer)
            if all(font.has_glyph(ord(c)) and (c.isspace() or font.glyph_advance(ord(c)) > 0) for c in text):
                return Face(f"VO{xref}", font, buffer)
        except Exception:  # noqa: BLE001 - damaged or unusual font: use a standard one
            continue
    return None


def _free_width(page: "pymupdf.Page", rect: "pymupdf.Rect") -> float:
    """Horizontal room for a new word before the next one on the same line."""
    middle = (rect.y0 + rect.y1) / 2
    after = [w for w in page.get_text("words")
             if w[1] < middle < w[3] and w[2] > rect.x1 + 0.5 and w[0] < page.rect.width]
    if not after:
        return page.rect.width - rect.x0 - 4
    following = min(after, key=lambda w: w[0])
    if following[0] <= rect.x1 + 0.5:  # the match is only a part of a word
        return rect.width
    return max(rect.width, following[0] - rect.x0 - 0.15 * rect.height)


def _insert_replacement(pg: "pymupdf.Page", text: str, face: Face, size: float, color,
                        origin: "pymupdf.Point", direction: tuple[float, float], room: float) -> None:
    """Write `text` where the old one was, narrowed when it would overlap what follows."""
    rot = _rotate_for(direction)
    if rot == 90:
        room = origin.y - pg.rect.y0 - 4
    elif rot == 270:
        room = pg.rect.y1 - origin.y - 4
    elif rot == 180:
        room = origin.x - pg.rect.x0 - 4
    width = face.length(text, size)
    if width > room > 0:
        # Up to 25% narrower letters keep the size of the line; beyond that shrink.
        squeeze = max(0.75, room / width)
        size *= min(1.0, room / (width * squeeze))
    else:
        squeeze = 1.0
    morph = (origin, pymupdf.Matrix(squeeze, 1)) if squeeze < 1 and rot == 0 else None
    if rot != 0 and squeeze < 1:
        size *= squeeze
    pg.insert_text(origin, text, fontsize=max(3.0, size), fontname=face.install(pg),
                   color=color, rotate=rot, morph=morph)


def annotate_text(data: bytes, page: int, needle: str, kind: str = "highlight",
                  color: str = "", opacity: float = 0.35, boxes=None) -> bytes:
    """Annota TUTTE le occorrenze di `needle` sulla pagina (1-based), oppure le
    righe selezionate a mano: `boxes` = lista di [x,y,w,h] in % della pagina.

    `kind` ∈ {highlight,underline,strikeout,squiggly}; `color` '#rrggbb'
    (default per tipo); `opacity` 0.05..1.0.
    """
    kind = (kind or "").strip().lower()
    if kind not in _ANNOT_KINDS:
        raise ValueError(f"Tipo annotazione non valido: {kind!r} (attesi {sorted(_ANNOT_KINDS)})")
    if not boxes and not (needle or "").strip():
        raise UserError("err.text_empty", "Testo da annotare vuoto")
    if boxes and not all(isinstance(box, (list, tuple)) and len(box) == 4 for box in boxes):
        raise ValueError("Riga selezionata non valida: atteso [x,y,w,h]")
    doc = _open(data)
    p = _norm_page(page, doc.page_count)
    pg = doc[p - 1]
    _derotate_page(pg)
    rects = [_rect_pct(pg, *box) for box in boxes] if boxes else pg.search_for(needle)
    if not rects:
        raise UserError("err.text_not_found", f"Testo non trovato: {needle!r}", text=needle)
    add = {
        "highlight": pg.add_highlight_annot,
        "underline": pg.add_underline_annot,
        "strikeout": pg.add_strikeout_annot,
        "squiggly": pg.add_squiggly_annot,
    }[kind]
    annot = add(quads=rects)
    annot.set_colors(stroke=_rgb(color or _ANNOT_DEFAULT_COLOR[kind]))
    annot.set_opacity(_clamp(opacity, 0.05, 1.0))
    annot.update()
    return _save(doc)


def add_note(data: bytes, page: int, x_pct: float, y_pct: float, text: str,
             icon: str = "Note", color: str = "#e2382c") -> bytes:
    """Aggiunge una nota a fumetto nel punto (x_pct, y_pct) della pagina."""
    if not (text or "").strip():
        raise UserError("err.text_empty", "Testo nota vuoto")
    if icon not in _NOTE_ICONS:
        raise ValueError(f"Icona nota non valida: {icon!r} (attese {sorted(_NOTE_ICONS)})")
    doc = _open(data)
    p = _norm_page(page, doc.page_count)
    pg = doc[p - 1]
    _derotate_page(pg)
    annot = pg.add_text_annot(_point_pct(pg, x_pct, y_pct), text, icon=icon)
    annot.set_colors(stroke=_rgb(color))
    annot.set_info(content=text)
    annot.update()
    return _save(doc)


def add_ink(data: bytes, page: int, strokes, color: str = "#e2382c", width: float = 2.0) -> bytes:
    """Disegna tratti a penna. `strokes` = lista di tratti, ognuno lista di [x_pct,y_pct]."""
    if not isinstance(strokes, (list, tuple)) or not strokes:
        raise UserError("err.ink_empty", "Nessun tratto penna da disegnare")
    doc = _open(data)
    p = _norm_page(page, doc.page_count)
    pg = doc[p - 1]
    _derotate_page(pg)
    handwriting = []
    for stroke in strokes:
        if not isinstance(stroke, (list, tuple)) or not stroke:
            raise ValueError("Ogni tratto penna richiede almeno un punto [x,y]")
        pts = []
        for pt in stroke:
            if not isinstance(pt, (list, tuple)) or len(pt) != 2:
                raise ValueError("Punto penna non valido: atteso [x,y]")
            point = _point_pct(pg, pt[0], pt[1])
            pts.append((point.x, point.y))
        if len(pts) == 1:  # a dot, as on an "i"
            pts.append((pts[0][0] + 0.1, pts[0][1] + 0.1))
        handwriting.append(pts)
    annot = pg.add_ink_annot(handwriting)
    annot.set_colors(stroke=_rgb(color))
    annot.set_border(width=_clamp(width, 0.3, 20.0))
    annot.update()
    return _save(doc)


def add_stamp(data: bytes, page: int, text: str, x_pct: float, y_pct: float,
              w_pct: float = 35.0, h_pct: float = 12.0,
              color: str = "#e2382c", font_size: float = 14.0, rotate: int = 0) -> bytes:
    """Aggiunge un timbro di testo (riquadro bordato) ruotabile di 0/90/180/270."""
    if not (text or "").strip():
        raise UserError("err.text_empty", "Testo timbro vuoto")
    try:
        rot = int(rotate)
    except (TypeError, ValueError):
        raise ValueError(f"Rotazione timbro non valida: {rotate!r}")
    if rot not in _ROT_VALUES:
        raise ValueError(f"Rotazione timbro non valida: {rotate} (permesse 0/90/180/270)")
    rgb = _rgb(color)
    face = face_for(text, "hebo")
    doc = _open(data)
    p = _norm_page(page, doc.page_count)
    pg = doc[p - 1]
    _derotate_page(pg)
    rect = _rect_pct(pg, x_pct, y_pct, w_pct, h_pct)
    pg.draw_rect(rect, color=rgb, width=1.2, dashes="[4 2] 0", stroke_opacity=0.75)
    name = face.install(pg)
    fs = _clamp(font_size, 6, 72)
    while True:
        trial = pg.new_shape()
        spare = trial.insert_textbox(rect, text, fontsize=fs, fontname=name, align=1, rotate=rot)
        if spare >= 0:
            break
        if fs < 2.0:
            raise UserError("err.stamp_small", "Il riquadro del timbro è troppo piccolo per il testo")
        fs *= 0.85
    # In the middle of the frame: half of the spare room goes before the first line.
    half = spare / 2
    room = rect + {0: (0, half, 0, 0), 90: (half, 0, 0, 0), 180: (0, 0, 0, -half), 270: (0, 0, -half, 0)}[rot]
    pg.insert_textbox(room, text, fontsize=fs, fontname=name, color=rgb, align=1, rotate=rot)
    return _save(doc)


def add_text(data: bytes, page: int, text: str, x_pct: float, y_pct: float,
             font_size: float = 12.0, color: str = "#141210", font: str = "helv") -> bytes:
    """Inserisce testo libero con angolo alto-sinistra in (x_pct, y_pct).

    Il testo va a capo nella larghezza residua della pagina; se non entra
    nemmeno ridotto, viene inserito su una sola riga.
    """
    if not (text or "").strip():
        raise UserError("err.text_empty", "Testo vuoto")
    f = (font or "helv").strip().lower()
    if f not in _BASE14:
        raise ValueError(f"Font non valido: {font!r} (attesi {sorted(_BASE14)})")
    fs = _clamp(font_size, 6, 96)
    rgb = _rgb(color)
    doc = _open(data)
    p = _norm_page(page, doc.page_count)
    pg = doc[p - 1]
    _derotate_page(pg)
    name = face_for(text, f).install(pg)
    start = _point_pct(pg, x_pct, y_pct)
    # Near the right or bottom edge the box moves back inside the page.
    x0 = min(start.x, max(0.0, pg.rect.width - 60))
    y0 = min(start.y, max(0.0, pg.rect.height - fs * 1.6 - 4))
    rect = pymupdf.Rect(x0, y0, pg.rect.width - 4, pg.rect.height - 4)
    while pg.insert_textbox(rect, text, fontsize=fs, fontname=name, color=rgb, align=0) < 0:
        if fs < 3.0:
            raise UserError("err.text_no_room", "Il testo non entra nella pagina da questo punto")
        fs *= 0.9
    return _save(doc)


def redact_with_report(data: bytes, needle: str = "", rects=None, page=None,
                       fill: str = "#000000") -> tuple[bytes, dict]:
    """True redaction plus a report of what was removed and what to check.

    `needle` is removed from every page and from the hidden places of the file.
    `rects` is either `{page: [[x_pct, y_pct, w_pct, h_pct], ...]}` or a list of
    rectangles that belong to `page` (1-based).
    """
    needle = (needle or "").strip()
    if not needle and not rects:
        raise UserError("err.redact_empty", "Specifica un testo da redigere o dei rettangoli")
    if rects and not isinstance(rects, dict):
        if page is None:
            raise ValueError("I rettangoli di redazione richiedono una pagina")
        rects = {page: rects}
    rgb = _rgb(fill, "colore copertura")
    doc = _open(data)
    areas: dict[int, list] = {}
    for number, boxes in (rects or {}).items():
        index = _norm_page(number, doc.page_count) - 1
        if not isinstance(boxes, (list, tuple)):
            raise ValueError("Rettangolo di redazione non valido: atteso [x,y,w,h]")
        for box in boxes:
            if not isinstance(box, (list, tuple)) or len(box) != 4:
                raise ValueError("Rettangolo di redazione non valido: atteso [x,y,w,h]")
            areas.setdefault(index, []).append(box)
    for pg in doc:
        if needle or pg.number in areas:
            _derotate_page(pg)
    areas = {i: [_rect_pct(doc[i], *box) for box in boxes] for i, boxes in areas.items()}
    report = redact_document(doc, needle, areas, rgb)
    out = _save(doc)
    with _open(out) as check:
        report["still_on"] = still_visible(check, report.pop("terms"))
    return out, report


def redact(data: bytes, needle: str = "", rects=None, page=None,
           fill: str = "#000000") -> bytes:
    """As `redact_with_report`, returning only the PDF."""
    return redact_with_report(data, needle, rects, page, fill)[0]


def find_replace(data: bytes, needle: str, replacement: str, pages=None,
                 fill: str | None = None) -> bytes:
    """Trova&sostituisci con stile originale; `replacement` vuoto = rimozione.

    Rimuove solo il testo e ne inserisce uno nuovo alla stessa posizione con
    font/size/colore originali: lo sfondo (grafica e immagini della pagina)
    resta intatto. `fill` opzionale dipinge il rettangolo di copertura.
    """
    needle = (needle or "")
    if not needle.strip():
        raise UserError("err.text_empty", "Testo da cercare vuoto")
    replacement = replacement or ""
    doc = _open(data)
    n = doc.page_count
    targets = _norm_list(pages, n, "pages") if pages else list(range(n))
    rgb_fill = _rgb(fill, "colore copertura") if fill else None
    found = 0
    for i in targets:
        pg = doc[i]
        _derotate_page(pg)
        quads = pg.search_for(needle, quads=True)
        if not quads:
            continue
        found += len(quads)
        jobs = []
        for quad in quads:
            rect = quad.rect
            font, size, color, span_origin, direction, original = _style_at(pg, rect)
            face = (_original_face(pg, original, replacement) or face_for(replacement, font)) if replacement else None
            jobs.append((rect, face, size, color, _match_origin(rect, span_origin, direction),
                         direction, _free_width(pg, rect)))
        remove_text(pg, quads)
        for rect, face, size, color, origin, direction, room in jobs:
            if rgb_fill:
                pg.draw_rect(rect, color=None, fill=rgb_fill)
            if replacement:
                _insert_replacement(pg, replacement, face, size, color, origin, direction, room)
    if not found:
        raise UserError("err.text_not_found", f"Testo non trovato: {needle!r}", text=needle)
    return _save(doc)


def _margin_line(page: "pymupdf.Page", text: str, align: float, vertical: str,
                 margin: float, size: float, color) -> None:
    """One line inside the page margins, on all four sides; long lines shrink to fit."""
    face = face_for(text)
    room = max(20.0, page.rect.width - 2 * margin)
    width = face.length(text, size)
    if width > room:
        size, width = size * room / width, room
    left = min(margin, page.rect.width / 2)
    y = margin + size if vertical == "top" else page.rect.height - margin
    page.insert_text((left + align * (room - width), y), text, fontsize=size,
                     fontname=face.install(page), color=color)


def number_pages(data: bytes, start: int = 1, prefix: str = "", suffix: str = "",
                 digits: int = 6, position: str = "br", font_size: float = 10.0,
                 color: str = "#141210", pages=None, margin: int = 24) -> bytes:
    """Numerazione/Bates: `prefix`+numero a `digits` cifre+`suffix` sulle pagine.

    `position` ∈ {tl,tc,tr,bl,bc,br}; il contatore avanza in ordine di pagina
    a partire da `start` (le pagine non selezionate non consumano numeri).
    """
    position = (position or "br").strip().lower()
    if position not in _POS_ALIGN:
        raise ValueError(f"Posizione non valida: {position!r} (attese {sorted(_POS_ALIGN)})")
    try:
        counter = int(start)
        nd = int(digits)
        mg = int(margin)
    except (TypeError, ValueError):
        raise ValueError("start/digits/margin devono essere interi")
    if counter < 0:
        raise ValueError("start non può essere negativo")
    nd = max(1, min(12, nd))
    fs = _clamp(font_size, 6, 72)
    rgb = _rgb(color)
    doc = _open(data)
    n = doc.page_count
    targets = _norm_list(pages, n, "pages") if pages else list(range(n))
    align_x, vertical = _POS_ALIGN[position]
    for i in targets:
        pg = doc[i]
        _derotate_page(pg)
        txt = f"{prefix}{counter:0{nd}d}{suffix}"
        _margin_line(pg, txt, align_x, vertical, mg, fs, rgb)
        counter += 1
    return _save(doc)


def header_footer(data: bytes, header: str = "", footer: str = "",
                  position: str = "center", font_size: float = 10.0,
                  color: str = "#141210", pages=None, margin: int = 24,
                  date: str = "") -> bytes:
    """Intestazione/piè di pagina. Placeholder: {page}, {pages}, {date}."""
    if not (header or "").strip() and not (footer or "").strip():
        raise UserError("err.margin_empty", "Specifica almeno l'intestazione o il piè di pagina")
    position = (position or "center").strip().lower()
    if position not in ("left", "center", "right"):
        raise ValueError(f"Posizione non valida: {position!r} (attese left/center/right)")
    try:
        mg = int(margin)
    except (TypeError, ValueError):
        raise ValueError(f"Margine non valido: {margin!r}")
    fs = _clamp(font_size, 6, 72)
    rgb = _rgb(color)
    doc = _open(data)
    n = doc.page_count
    targets = _norm_list(pages, n, "pages") if pages else list(range(n))
    align_x = {"left": 0.0, "center": 0.5, "right": 1.0}[position]
    for i in targets:
        pg = doc[i]
        _derotate_page(pg)
        subs = {"{page}": str(i + 1), "{pages}": str(n), "{date}": date}
        for text, vertical in ((header, "top"), (footer, "bottom")):
            if not (text or "").strip():
                continue
            txt = text
            for k, v in subs.items():
                txt = txt.replace(k, v)
            _margin_line(pg, txt, align_x, vertical, mg, fs, rgb)
    return _save(doc)


def insert_blank_page(data: bytes, at: int = 1, count: int = 1) -> bytes:
    """Inserisce `count` pagine bianche PRIMA della pagina `at` (1-based; n+1 = in coda)."""
    doc = _open(data)
    n = doc.page_count
    try:
        at_i = int(at)
        cnt = int(count)
    except (TypeError, ValueError):
        raise ValueError("at/count devono essere interi")
    if at_i < 1 or at_i > n + 1:
        raise UserError("err.page_range", f"at fuori range: {at_i} (attesi 1..{n + 1})", page=at_i, n=n + 1)
    if cnt < 1 or cnt > 50:
        raise ValueError(f"count fuori range: {cnt} (attesi 1..50)")
    w, h = (doc[0].rect.width, doc[0].rect.height) if n else (595.0, 842.0)
    for k in range(cnt):
        doc.new_page(pno=at_i - 1 + k, width=w, height=h)
    return _save(doc)


def extract_pages(data: bytes, pages) -> bytes:
    """Estrae le pagine indicate (1-based, nell'ordine dato) in un nuovo PDF."""
    doc = _open(data)
    idxs = _norm_list(pages, doc.page_count, "pages")
    if not idxs:
        raise UserError("err.pages_none", "Nessuna pagina da estrarre")
    keep_pages(doc, idxs)
    return _save(doc)


_FIELD_KINDS = {
    pymupdf.PDF_WIDGET_TYPE_TEXT: "text",
    pymupdf.PDF_WIDGET_TYPE_CHECKBOX: "checkbox",
    pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON: "radiobutton",
    pymupdf.PDF_WIDGET_TYPE_COMBOBOX: "combobox",
    pymupdf.PDF_WIDGET_TYPE_LISTBOX: "listbox",
}
_TRUE_WORDS = {"1", "true", "yes", "on", "x", "si", "sì"}


def _on_state(widget) -> str:
    try:
        return str(widget.on_state() or "Yes")
    except Exception:  # noqa: BLE001 - buttons without a normal appearance
        return "Yes"


def _choices(widget) -> list[list[str]]:
    """[[stored value, visible label], ...] of a list field."""
    out = []
    for item in widget.choice_values or []:
        pair = item if isinstance(item, (list, tuple)) else (item, item)
        out.append([str(pair[0]), str(pair[-1])])
    return out


def form_fields(data: bytes) -> list[dict]:
    """List the fields a person can fill, once per name.

    Each entry has `page` (first occurrence), `name`, `type`, `value` and, when
    they apply, `options` ([[value, label]]), `label`, `multiline`, `readonly`.
    """
    doc = _open(data)
    fields: dict[str, dict] = {}
    for page in doc:
        for w in page.widgets() or []:
            kind = _FIELD_KINDS.get(w.field_type)
            if not kind or not w.field_name:
                continue
            value = "" if w.field_value is None else str(w.field_value)
            entry = fields.get(w.field_name)
            if entry is None:
                entry = fields[w.field_name] = {
                    "page": page.number + 1, "name": w.field_name, "type": kind, "value": value,
                }
                if w.field_flags & pymupdf.PDF_FIELD_IS_READ_ONLY:
                    entry["readonly"] = True
                if w.field_label:
                    entry["label"] = w.field_label
                if kind == "text" and w.field_flags & pymupdf.PDF_TX_FIELD_IS_MULTILINE:
                    entry["multiline"] = True
                elif kind in ("combobox", "listbox"):
                    entry["options"] = _choices(w)
            if kind == "radiobutton":
                state = _on_state(w)
                options = entry.setdefault("options", [])
                if [state, state] not in options:
                    options.append([state, state])
                if value not in ("", "Off"):
                    entry["value"] = value
    return list(fields.values())


def fill_form(data: bytes, fields: dict) -> bytes:
    """Fill the given fields, on every page where they appear."""
    if not isinstance(fields, dict) or not fields:
        raise ValueError("Nessun campo modulo da compilare")
    wanted = {str(k): v for k, v in fields.items()}
    doc = _open(data)
    seen: set[str] = set()
    for page in doc:
        for w in page.widgets() or []:
            if w.field_name not in wanted:
                continue
            seen.add(w.field_name)
            raw = wanted[w.field_name]
            text = "" if raw is None else str(raw)
            if w.field_type in (pymupdf.PDF_WIDGET_TYPE_CHECKBOX, pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON):
                state = _on_state(w)
                on = text == state
                if w.field_type == pymupdf.PDF_WIDGET_TYPE_CHECKBOX:
                    on = on or raw is True or text.strip().casefold() in _TRUE_WORDS
                w.field_value = state if on else "Off"
            else:
                w.field_value = text
            w.update()
    if not seen:
        raise UserError("err.form_none", "Il PDF non contiene campi modulo compilabili")
    missing = set(wanted) - seen
    if missing:
        names = ", ".join(sorted(missing))
        raise UserError("err.form_missing", f"Campi non trovati: {names}", names=names)
    return _save(doc)


# --------------------------------------------------------------------------
# Sicurezza: protezione con password (AES-256) e rimozione
# --------------------------------------------------------------------------
class PasswordError(ValueError):
    """Password mancante/errata o PDF non apribile con la password data."""


_PERM_PRINT = pymupdf.PDF_PERM_PRINT | pymupdf.PDF_PERM_PRINT_HQ
_PERM_COPY = pymupdf.PDF_PERM_COPY | pymupdf.PDF_PERM_ACCESSIBILITY
_PERM_MODIFY = (pymupdf.PDF_PERM_MODIFY | pymupdf.PDF_PERM_ANNOTATE
                | pymupdf.PDF_PERM_FORM | pymupdf.PDF_PERM_ASSEMBLE)


def _permissions(allow_print: bool, allow_copy: bool, allow_modify: bool) -> int:
    """Bitmask permessi PDF: stampa, copia/testo accessibile, modifica completa."""
    perms = 0
    if allow_print:
        perms |= _PERM_PRINT
    if allow_copy:
        perms |= _PERM_COPY
    if allow_modify:
        perms |= _PERM_MODIFY
    return perms


def is_protected(data: bytes) -> bool:
    """True se il PDF richiede una password per l'apertura."""
    doc = _open(data, allow_locked=True)
    try:
        return bool(doc.needs_pass)
    finally:
        doc.close()


def protect(
    data: bytes,
    user_pw: str,
    owner_pw: str = "",
    allow_print: bool = True,
    allow_copy: bool = True,
    allow_modify: bool = False,
) -> bytes:
    """Cifra il PDF in AES-256. `user_pw` serve per aprirlo. Se `owner_pw` è
    vuoto ne viene generato uno casuale, così i permessi valgono davvero anche
    per chi conosce la password di apertura. Ritorna i bytes cifrati."""
    if not user_pw:
        raise PasswordError("password mancante")
    doc = _open(data)
    try:
        doc.save(
            buf := io.BytesIO(),
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            user_pw=user_pw, owner_pw=(owner_pw or secrets.token_urlsafe(16)),
            permissions=_permissions(allow_print, allow_copy, allow_modify),
            garbage=3, deflate=True,
        )
        return buf.getvalue()
    finally:
        doc.close()


def unprotect(data: bytes, password: str = "") -> bytes:
    """Rimuove la cifratura dopo aver verificato la password richiesta."""
    doc = _open(data, allow_locked=True)
    try:
        if doc.xref_get_key(-1, "Encrypt")[0] == "null":
            return bytes(data)
        owner_only = not doc.needs_pass
        authenticated = doc.authenticate(password or "")
        if not authenticated or (owner_only and authenticated not in (4, 6)):
            raise PasswordError("password errata")
        if doc.page_count > MAX_PAGES:
            raise ValueError(f"PDF con {doc.page_count} pagine (max {MAX_PAGES} supportate)")
        doc.save(buf := io.BytesIO(), encryption=pymupdf.PDF_ENCRYPT_NONE,
                 garbage=3, deflate=True)
        return buf.getvalue()
    finally:
        doc.close()
