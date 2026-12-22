"""Shared opening, saving and page selection for PDF documents."""
from __future__ import annotations

import io

import pymupdf

from .errors import UserError


class LockedPdfError(UserError):
    """The PDF needs its password before any other tool can work on it."""

    def __init__(self) -> None:
        super().__init__("err.pdf_locked", "PDF protetto da password: sbloccalo prima con «Rimuovi password»")


def open_pdf(data: bytes, *, max_pages: int | None = None, allow_locked: bool = False) -> "pymupdf.Document":
    """Open PDF bytes or raise an error the user can understand."""
    if not data:
        raise UserError("err.pdf_empty", "PDF vuoto")
    try:
        doc = pymupdf.Document(stream=data, filetype="pdf")
    except Exception as e:  # noqa: BLE001 - MuPDF raises several unrelated types
        raise UserError("err.pdf_invalid", f"PDF non valido: {e}") from e
    if doc.needs_pass and not allow_locked:
        doc.close()
        raise LockedPdfError()
    if max_pages and doc.page_count > max_pages:
        n = doc.page_count
        doc.close()
        raise UserError("err.pdf_too_many_pages", f"PDF con {n} pagine (max {max_pages} supportate)",
                        n=n, max=max_pages)
    return doc


def save_pdf(doc: "pymupdf.Document") -> bytes:
    """Full rewrite: objects that are no longer referenced are dropped."""
    doc.save(buf := io.BytesIO(), garbage=3, deflate=True)
    return buf.getvalue()


def _erase_page(doc: "pymupdf.Document", index: int) -> None:
    """Empty a page that is about to be dropped.

    Bookmarks, form fields or the structure tree can keep a removed page object
    alive in the saved file. Emptying it first guarantees that its text and
    images are really gone, whatever still points to it.
    """
    page = doc[index]
    for widget in list(page.widgets() or []):
        page.delete_widget(widget)
    xref = page.xref
    for key in ("Contents", "Resources", "Annots", "Thumb", "Metadata", "PieceInfo", "AA"):
        if doc.xref_get_key(xref, key)[0] != "null":
            doc.xref_set_key(xref, key, "null")


def keep_pages(doc: "pymupdf.Document", order: list[int]) -> None:
    """Keep only `order` (0-based, may repeat), preserving title, bookmarks and links."""
    dropped = set(range(doc.page_count)) - set(order)
    for index in dropped:
        _erase_page(doc, index)
    if dropped:
        # The structure tree may carry the text of removed pages (ActualText, Alt).
        catalog = doc.pdf_catalog()
        for key in ("StructTreeRoot", "MarkInfo"):
            if doc.xref_get_key(catalog, key)[0] != "null":
                doc.xref_set_key(catalog, key, "null")
    doc.select(list(order))
