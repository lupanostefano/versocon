"""The made-up document of the guided tour: three pages with real, selectable text."""
from __future__ import annotations

import pymupdf

from .pdftext import face_for

_INK = (0.16, 0.05, 0.05)
_SOFT = (0.42, 0.36, 0.34)
_RED = (0.85, 0.0, 0.05)
_SAND = (0.98, 0.91, 0.78)


def practice_pdf(text) -> bytes:
    """Build the document; `text(name)` gives each sentence in the user's language."""
    doc = pymupdf.open()

    def write(page, x, y, words, size=12, color=_INK, font="helv", right=False):
        face = face_for(words, font)
        if right:
            x -= face.length(words, size)
        page.insert_text((x, y), words, fontsize=size, fontname=face.install(page), color=color)

    def sheet(title):
        page = doc.new_page(width=595, height=842)
        page.draw_rect(pymupdf.Rect(0, 0, 595, 14), color=None, fill=_RED)
        write(page, 60, 110, title, 28, font="hebo")
        return page

    first = sheet(text("title"))
    write(first, 60, 142, text("client"), 13, _SOFT)
    write(first, 60, 188, text("intro"), 13)
    y = 250
    for name, amount in (("item1", "850,00 €"), ("item2", "420,00 €"), ("item3", "310,00 €")):
        write(first, 60, y, text(name), 13)
        write(first, 535, y, amount, 13, right=True)
        first.draw_line((60, y + 14), (535, y + 14), color=(0.86, 0.82, 0.8), width=0.7)
        y += 40
    first.draw_rect(pymupdf.Rect(60, y - 4, 535, y + 34), color=None, fill=_SAND)
    write(first, 74, y + 20, text("total"), 14, font="hebo")
    write(first, 521, y + 20, "1.580,00 €", 14, font="hebo", right=True)

    second = sheet(text("notes"))
    write(second, 60, 160, text("client"), 13)
    write(second, 60, 190, text("secret"), 13)
    third = sheet(text("extra"))
    write(third, 60, 160, text("extra_p"), 13)
    doc.set_metadata({"title": text("title"), "producer": "VersoCon"})
    data = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return data
