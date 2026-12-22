"""Fonts for text written into PDFs, beyond the Latin-1 set of the base-14 fonts.

The standard PDF fonts only cover Western European characters: anything else
was silently written as "?" or "·". Other alphabets use the full fonts that
ship with MuPDF, embedded in the document (the large CJK one is reduced to the
characters really used). Unsupported characters raise an error instead of being
replaced behind the user's back.
"""
from __future__ import annotations

import io
from functools import lru_cache

import pymupdf

from .errors import UserError


@lru_cache(maxsize=None)
def _font(name: str) -> "pymupdf.Font":
    return pymupdf.Font(name)


def _covers(font: "pymupdf.Font", text: str) -> bool:
    return all(c.isspace() or font.has_glyph(ord(c)) for c in text)


@lru_cache(maxsize=8)
def _subset_cjk(chars: str) -> bytes:
    from fontTools import subset
    from fontTools.ttLib import TTFont

    options = subset.Options()
    options.notdef_outline = True
    options.name_IDs = ["*"]
    font = TTFont(io.BytesIO(_font("cjk").buffer))
    subsetter = subset.Subsetter(options)
    subsetter.populate(text=chars + " ")
    subsetter.subset(font)
    font.save(out := io.BytesIO())
    return out.getvalue()


class Face:
    """One font able to draw a given text on any page."""

    def __init__(self, name: str, font: "pymupdf.Font | None" = None, buffer: bytes = b""):
        self.name, self._metrics, self._buffer = name, font, buffer

    def length(self, text: str, size: float) -> float:
        if self._metrics is None:
            return pymupdf.get_text_length(text, fontname=self.name, fontsize=size)
        return self._metrics.text_length(text, fontsize=size)

    def install(self, page: "pymupdf.Page") -> str:
        """Make the font available on `page` and return its resource name."""
        if self._buffer:
            page.insert_font(fontname=self.name, fontbuffer=self._buffer)
        return self.name


def _is_latin1(text: str) -> bool:
    return all(c in "\n\t" or 32 <= ord(c) < 127 or 160 <= ord(c) < 256 for c in text)


def face_for(text: str, base14: str = "helv") -> Face:
    """Font closest to `base14` that can draw every character of `text`."""
    if _is_latin1(text) or base14 in ("symb", "zadb"):
        return Face(base14)
    font = _font(base14)
    if _covers(font, text):
        return Face(f"VC{base14}", font, font.buffer)
    cjk = _font("cjk")
    if _covers(cjk, text):
        chars = "".join(sorted(set(text)))
        buffer = _subset_cjk(chars)
        # The name depends on the subset: two texts on one page need two fonts.
        return Face(f"VCJ{abs(hash(chars)) % 10**8}", cjk, buffer)
    missing = "".join(sorted({c for c in text if not c.isspace() and not cjk.has_glyph(ord(c))}))[:12]
    raise UserError("err.font_missing", f"Caratteri non disponibili nei font inclusi: {missing}", chars=missing)
