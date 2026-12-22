"""A comparison between two PDFs written as a PDF: before and after, with the changed words marked."""
from __future__ import annotations

import io
import re
from datetime import date
from difflib import SequenceMatcher
from html import escape

import pymupdf

# Words, single CJK characters, or runs of anything else.
_TOKEN = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]|\w+|\s+|[^\w\s]")
_SHEET = pymupdf.paper_rect("a4")
_FRAME = _SHEET + (50, 54, -50, -54)
_CSS = """
body { font-family: sans-serif; font-size: 10pt; line-height: 1.5; color: #1b1b1d; }
h1 { font-size: 20pt; margin: 0 0 4pt 0; }
h2 { font-size: 13pt; margin: 20pt 0 4pt 0; }
h3 { font-size: 10pt; margin: 10pt 0 2pt 0; color: #6b5f5c; }
p { margin: 0 0 6pt 0; }
.meta { color: #6b5f5c; }
del { color: #b0000b; text-decoration: line-through; font-weight: bold; }
ins { color: #0b3a7a; text-decoration: underline; font-weight: bold; }
"""


def marked(before: str, after: str) -> tuple[str, str]:
    """Both texts as HTML, with removed words in <del> and added words in <ins>."""
    old, new = _TOKEN.findall(before), _TOKEN.findall(after)
    left, right = [], []
    for kind, a, b, c, d in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        gone, come = escape("".join(old[a:b])), escape("".join(new[c:d]))
        left.append(gone if kind == "equal" or not gone.strip() else f"<del>{gone}</del>")
        right.append(come if kind == "equal" or not come.strip() else f"<ins>{come}</ins>")
    return "".join(left), "".join(right)


def _paragraphs(html: str) -> str:
    return "".join(f"<p>{line}</p>" for line in re.split(r"\n+", html) if line.strip()) or "<p>—</p>"


def comparison_pdf(result: dict, names: list[str], words: dict[str, str]) -> bytes:
    """`result` comes from ``pdfedit.compare_text``; `words` holds the translated labels."""
    parts = [f"<h1>{escape(words['title'])}</h1>",
             f"<p class='meta'>{escape(words['original'])}: {escape(names[0])} ({result['old_pages']})<br/>"
             f"{escape(words['revised'])}: {escape(names[1])} ({result['new_pages']})<br/>{date.today().isoformat()}</p>"]
    if not result["changes"]:
        parts.append(f"<p>{escape(words['same'])}</p>")
    for change in result["changes"]:
        pages = " → ".join(str(n) if n else "—" for n in (change["old_page"], change["new_page"]))
        before, after = marked(change["before"], change["after"])
        parts.append(f"<h2>{escape(words['page_n'].replace('{n}', pages))} · {escape(words[change['status']])}</h2>")
        for key, text, page in (("original", before, change["old_page"]), ("revised", after, change["new_page"])):
            if page:
                parts.append(f"<h3>{escape(words[key])}</h3>{_paragraphs(text)}")
    out = io.BytesIO()
    writer = pymupdf.DocumentWriter(out)
    pymupdf.Story("".join(parts), user_css=_CSS).write(writer, lambda _n, _filled: (_SHEET, _FRAME, None))
    writer.close()
    return out.getvalue()
