"""True redaction: the content is removed, on the page and everywhere it hides.

Covering a name on the page is not enough: the same text usually survives in
the title, bookmarks, comments, links, form values and accessibility tags.
"""
from __future__ import annotations

import html
import re

import pymupdf

from .errors import UserError

MASK = "███"
_LITERAL = r"\((?:\\.|[^\\()])*\)"
_HEX = r"(?<!<)<[0-9A-Fa-f\s]*>"
_STRINGS = re.compile(f"{_LITERAL}|{_HEX}", re.S)
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f"}


def _normal(text: str) -> str:
    return " ".join(text.split()).casefold()


def _pattern(terms: list[str]) -> "re.Pattern[str]":
    ordered = sorted(terms, key=len, reverse=True)
    return re.compile("|".join(r"\s+".join(map(re.escape, t.split())) for t in ordered), re.I)


def _decode(token: str) -> str:
    """Text of a PDF string token as printed by MuPDF."""
    if token[0] == "<":
        digits = re.sub(r"\s", "", token[1:-1])
        raw = bytes.fromhex(digits + "0" * (len(digits) % 2))
    else:
        def unescape(m):
            code = m.group(1)
            return chr(int(code, 8) & 255) if code[0] in "01234567" else _ESCAPES.get(code, code)
        raw = re.sub(r"\\([0-7]{1,3}|.)", unescape, token[1:-1], flags=re.S).encode("latin-1", "replace")
    if raw[:2] == b"\xfe\xff":
        return raw[2:].decode("utf-16-be", "replace")
    if raw[:2] == b"\xff\xfe":
        return raw[2:].decode("utf-16-le", "replace")
    if raw[:3] == b"\xef\xbb\xbf":
        return raw[3:].decode("utf-8", "replace")
    return raw.decode("latin-1")


def _encode(text: str) -> str:
    return "<" + (b"\xfe\xff" + text.encode("utf-16-be")).hex() + ">"


def _scrub_objects(doc: "pymupdf.Document", pattern: "re.Pattern[str]") -> int:
    """Mask `pattern` in every text string of the document structure."""
    hits = 0

    def clean(match):
        nonlocal hits
        token = match.group(0)
        text = _decode(token)
        masked, n = pattern.subn(MASK, text)
        if not n:
            return token
        hits += n
        return _encode(masked)

    for xref in range(1, doc.xref_length()):
        try:
            source = doc.xref_object(xref, compressed=True)
        except Exception:  # noqa: BLE001 - free or damaged entries hold no text
            continue
        if "/Registry" in source or "/FontDescriptor" in source:
            continue
        if "(" in source or "<" in source.replace("<<", ""):
            cleaned = _STRINGS.sub(clean, source)
            if cleaned != source:
                doc.update_object(xref, cleaned)
        if doc.xref_get_key(xref, "Type")[1] == "/Metadata" and doc.xref_is_stream(xref):
            xml = (doc.xref_stream(xref) or b"").decode("utf-8", "replace")
            masked, n = pattern.subn(MASK, html.unescape(xml))
            if n:
                hits += n
                # Entities were resolved to match the text: a packet that cannot
                # be rebuilt safely is dropped instead of being left readable.
                safe, m = pattern.subn(MASK, xml)
                doc.update_stream(xref, (safe if m == n else "").encode("utf-8"))
    return hits


def _clean_fields(page: "pymupdf.Page", pattern, boxes) -> int:
    """Form values draw their own appearance: update them, not only the string."""
    hits = 0
    for widget in list(page.widgets() or []):
        value = "" if widget.field_value is None else str(widget.field_value)
        inside = any(widget.rect.intersects(box) for box in boxes)
        found = bool(pattern and pattern.search(value))
        if not inside and not found:
            continue
        if widget.field_type == pymupdf.PDF_WIDGET_TYPE_TEXT:
            if value:
                widget.field_value = "" if inside else pattern.sub(MASK, value)
                widget.update()
                hits += 1
        else:
            page.delete_widget(widget)
            hits += 1
    return hits


def _clean_annotations(page: "pymupdf.Page", pattern, boxes) -> int:
    """Remove comments under a box and those that show the text themselves."""
    hits = 0
    annot = page.first_annot
    while annot:
        info = annot.info
        text = " ".join(filter(None, (info.get("content"), info.get("subject"))))
        inside = any(annot.rect.intersects(box) for box in boxes)
        shows_text = annot.type[1] in ("FreeText", "Stamp") and pattern and pattern.search(text)
        if inside or shows_text:
            annot = page.delete_annot(annot)
            hits += 1
        else:
            annot = annot.next
    return hits


def _slice(quad: "pymupdf.Quad", top: float, bottom: float, trim: float = 0.0) -> "pymupdf.Rect":
    """Part of a text quad between two fractions of its height, any direction."""
    def mix(a, b, t):
        return pymupdf.Point(a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t)
    side = trim / max(trim * 4, abs(quad.ur - quad.ul))
    points = []
    for t in (top, bottom):
        left, right = mix(quad.ul, quad.ll, t), mix(quad.ur, quad.lr, t)
        points += [mix(left, right, side), mix(left, right, 1 - side)]
    rect = pymupdf.Rect(points[0], points[0])
    for point in points[1:]:
        rect |= point
    return rect


def remove_text(page: "pymupdf.Page", quads) -> None:
    """Remove exactly the matched characters.

    MuPDF drops every character whose box touches the redaction area, and boxes
    of adjacent lines overlap: with the full rectangle the lines above and below
    disappeared too. A thin strip through the middle touches one line only.
    """
    if not quads:
        return
    for quad in quads:
        page.add_redact_annot(_slice(quad, 0.42, 0.58, trim=0.2), fill=False, cross_out=False)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                          graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                          text=pymupdf.PDF_REDACT_TEXT_REMOVE)


def _text_under(page: "pymupdf.Page", boxes) -> list["pymupdf.Quad"]:
    """Runs of characters that a drawn box hides, as they look on the page.

    A character counts when the box reaches its visible part: the empty space
    above and below it overlaps the next lines and must not drag them along.
    """
    runs = []
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", ()):
            for span in line["spans"]:
                run = None
                for char in span["chars"]:
                    quad = pymupdf.recover_char_quad(line["dir"], span, char)
                    shape = _slice(quad, 0.3, 0.76, trim=0.3)
                    if not any(shape.x0 < b.x1 and shape.x1 > b.x0 and shape.y0 < b.y1 and shape.y1 > b.y0
                               for b in boxes):
                        run = None
                    elif run is None:
                        run = quad
                        runs.append(run)
                    else:
                        run = runs[-1] = pymupdf.Quad(run.ul, quad.ur, run.ll, quad.lr)
    return runs


def _cover(page: "pymupdf.Page", boxes, fill, drawn: bool = False) -> None:
    graphics = pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED
    if drawn:
        # Handwriting or outlined text that crosses the box must not survive.
        for path in page.get_drawings():
            if len(path["items"]) > 8 or any(item[0] == "c" for item in path["items"]):
                if any(path["rect"].intersects(b) and path["rect"] not in b for b in boxes):
                    graphics = pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED
                    break
    for box in boxes:
        page.add_redact_annot(box, fill=fill, cross_out=False)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS, graphics=graphics,
                          text=pymupdf.PDF_REDACT_TEXT_NONE)


def _text_boxes(page: "pymupdf.Page", quads) -> list["pymupdf.Rect"]:
    images = [pymupdf.Rect(info["bbox"]) for info in page.get_image_info()]
    boxes = []
    for quad in quads:
        full = _slice(quad, 0, 1)
        if any(full.intersects(image) for image in images):
            boxes.append((full + (-1, -1, 1, 1)) & page.rect)  # scans: cover the ink too
        else:
            boxes.append(_slice(quad, 0.13, 0.97))
    return boxes


def redact_document(doc: "pymupdf.Document", needle: str, areas: dict[int, list], fill) -> dict:
    """Redact `needle` everywhere and/or `areas` ({0-based page: [Rect]}).

    Returns what was done and what the user should still check.
    """
    terms = [needle] if needle else []
    drawn_terms: set[str] = set()
    for index, boxes in areas.items():
        for box in boxes:
            for line in doc[index].get_textbox(box).splitlines():
                if len(_normal(line)) >= 5:
                    drawn_terms.add(" ".join(line.split()))
    pattern = _pattern(terms) if terms else None
    hidden_pattern = _pattern(terms + sorted(drawn_terms)) if terms or drawn_terms else None

    zones, pages, extra = 0, [], 0
    for index in range(doc.page_count):
        page = doc[index]
        boxes = areas.get(index, [])
        extra += _clean_fields(page, hidden_pattern, boxes)
        extra += _clean_annotations(page, hidden_pattern, boxes)
        quads = page.search_for(needle, quads=True) if needle else []
        if quads:
            covers = _text_boxes(page, quads)
            remove_text(page, quads)
            _cover(page, covers, fill)
        if boxes:
            remove_text(page, _text_under(page, boxes))
            _cover(page, boxes, fill, drawn=True)
        if quads or boxes:
            zones += len(quads) + len(boxes)
            pages.append(index + 1)
    if hidden_pattern:
        extra += _scrub_objects(doc, hidden_pattern)

    unreadable = [p.number + 1 for p in doc if not p.get_text().strip() and p.get_images()] if needle else []
    if needle and not zones and not extra:
        if unreadable:
            raise UserError("err.redact_scan", "Testo non trovato: alcune pagine sono immagini. "
                            "Usa prima «PDF ricercabile (OCR)» oppure disegna i riquadri.")
        raise UserError("err.text_not_found", f"Testo non trovato: {needle!r}", text=needle)
    return {"zones": zones, "pages": pages, "hidden": extra, "unreadable": unreadable,
            "attachments": doc.embfile_count(), "terms": terms + sorted(drawn_terms)}


def still_visible(doc: "pymupdf.Document", terms: list[str]) -> list[int]:
    """Pages where a redacted text can still be read, checked on the saved file."""
    wanted = [_normal(t) for t in terms]
    if not wanted:
        return []
    return [p.number + 1 for p in doc if any(t in _normal(p.get_text()) for t in wanted)]
