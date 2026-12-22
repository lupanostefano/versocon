"""Data safety of the PDF editor: what is removed must be gone, the rest must stay."""
import json

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.main import app
from converters import pdfedit
from converters.errors import UserError
from converters.pdfdoc import LockedPdfError

client = TestClient(app)


def _open(data):
    return pymupdf.open(stream=data, filetype="pdf")


def _doc(*texts, size=11):
    doc = pymupdf.open()
    for text in texts:
        doc.new_page().insert_text((60, 100), text, fontsize=size)
    return doc


def _raw_text(data):
    """Every readable string of the file, page streams included."""
    doc = _open(data)
    parts = []
    for xref in range(1, doc.xref_length()):
        parts.append(doc.xref_object(xref, compressed=True))
        if doc.xref_is_stream(xref):
            parts.append((doc.xref_stream(xref) or b"").decode("latin-1"))
    return "\n".join(parts)


def _edit(data, **form):
    return client.post("/api/pdf-edit", files={"file": ("doc.pdf", data, "application/pdf")}, data=form)


def _result(response):
    assert response.status_code == 200, response.text
    return client.get(response.json()["results"][0]["download"]).content


# ── redaction ────────────────────────────────────────────────────────────────

def test_rectangles_stay_on_their_page():
    data = _doc("IBAN UNO", "IBAN DUE", "IBAN TRE").tobytes()
    response = _edit(data, action="redact", page_num="1", redact_rects=json.dumps({"3": [[5, 8, 60, 6]]}))
    pages = [p.get_text() for p in _open(_result(response))]
    assert "IBAN UNO" in pages[0] and "IBAN DUE" in pages[1]
    assert "TRE" not in pages[2] and "IBAN" not in pages[2]
    assert response.json()["redaction"]["pages"] == [3]


def test_adjacent_tight_lines_survive():
    doc = pymupdf.open()
    page = doc.new_page()
    for i in range(5):
        page.insert_text((60, 100 + i * 10), f"riga {i} segreto{i}", fontsize=10)
    out = _open(pdfedit.redact(doc.tobytes(), needle="segreto2"))[0].get_text()
    assert "segreto2" not in out
    assert all(f"riga {i}" in out for i in range(5))
    assert all(f"segreto{i}" in out for i in (0, 1, 3, 4))


def test_replace_keeps_adjacent_lines():
    doc = pymupdf.open()
    page = doc.new_page()
    for i in range(3):
        page.insert_text((60, 100 + i * 10), f"riga {i} parola fine", fontsize=10)
    out = _open(pdfedit.find_replace(doc.tobytes(), "riga 1", "RIGA X"))[0].get_text()
    assert "RIGA X" in out and "riga 0 parola fine" in out and "riga 2 parola fine" in out
    assert out.count("parola fine") == 3


def _full_of_rossi():
    doc = _doc("Mario Rossi paga", "altro testo")
    page = doc[0]
    note = page.add_highlight_annot(page.search_for("Mario"))
    note.set_info(content="chiamare Rossi", title="rossi")
    note.update()
    page.add_text_annot((300, 300), "vedi Rossi")
    page.add_freetext_annot((300, 400, 500, 430), "Rossi libero")
    page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(60, 200, 200, 220),
                      "uri": "mailto:rossi@example.com"})
    field = pymupdf.Widget()
    field.field_name, field.field_type = "nome", pymupdf.PDF_WIDGET_TYPE_TEXT
    field.rect, field.field_value = pymupdf.Rect(60, 500, 250, 520), "Sig. Rossi"
    doc[1].add_widget(field)
    doc.set_toc([[1, "Contratto Rossi", 1]])
    doc.set_metadata({"title": "Contratto Rossi", "author": "Rossi Ł"})
    doc.set_xml_metadata("<x:xmpmeta xmlns:x='adobe:ns:meta/'><t>Rossi</t></x:xmpmeta>")
    return doc.tobytes()


def test_text_redaction_cleans_hidden_places():
    out, report = pdfedit.redact_with_report(_full_of_rossi(), needle="Rossi")
    doc = _open(out)
    assert "rossi" not in str(doc.metadata).lower()
    assert "rossi" not in str(doc.get_toc()).lower() and "Contratto" in str(doc.get_toc())
    assert "rossi" not in doc.get_xml_metadata().lower()
    for page in doc:
        assert "rossi" not in page.get_text().lower()
        assert "rossi" not in str([a.info for a in page.annots()]).lower()
        assert "rossi" not in str(page.get_links()).lower()
        assert "rossi" not in str([w.field_value for w in page.widgets()]).lower()
    assert "altro testo" in doc[1].get_text() and "paga" in doc[0].get_text()
    raw = _raw_text(out).lower()
    assert "rossi" not in raw and "rossi".encode("utf-16-be").hex() not in raw
    assert report["hidden"] >= 6 and report["still_on"] == []


def test_rectangle_report_tells_where_the_text_remains():
    data = _doc("IT60X0542811101", "IT60X0542811101").tobytes()
    _, report = pdfedit.redact_with_report(data, rects={2: [[5, 8, 60, 6]]})
    assert report["pages"] == [2] and report["still_on"] == [1]


def test_scan_without_text_suggests_ocr():
    doc = pymupdf.open()
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 40))
    pix.clear_with(200)
    doc.new_page().insert_image((0, 0, 500, 700), pixmap=pix)
    with pytest.raises(UserError) as error:
        pdfedit.redact(doc.tobytes(), needle="Rossi")
    assert error.value.key == "err.redact_scan"


def test_curves_crossing_a_box_are_removed():
    doc = pymupdf.open()
    page = doc.new_page()
    page.draw_bezier((50, 100), (100, 50), (150, 150), (400, 100))
    out = _open(pdfedit.redact(doc.tobytes(), rects=[[5, 5, 20, 20]], page=1))
    assert not any(item[0] == "c" for path in out[0].get_drawings() for item in path["items"])


# ── pages ────────────────────────────────────────────────────────────────────

def _structured():
    doc = _doc("SEGRETO1", "SEGRETO2", "SEGRETO3", "SEGRETO4")
    doc.set_toc([[1, "Primo", 1], [1, "Secondo", 2], [1, "Quarto", 4]])
    doc.set_metadata({"title": "Titolo"})
    xref = doc.get_new_xref()
    doc.update_object(xref, f"<</Type/StructTreeRoot/K<</S/P/Pg {doc[1].xref} 0 R/ActualText(SEGRETO2)>>>>")
    doc.xref_set_key(doc.pdf_catalog(), "StructTreeRoot", f"{xref} 0 R")
    return doc.tobytes()


def test_deleted_page_is_really_gone_and_outline_stays():
    out = pdfedit.delete_pages(_structured(), [2])
    doc = _open(out)
    assert [p.get_text().strip() for p in doc] == ["SEGRETO1", "SEGRETO3", "SEGRETO4"]
    assert doc.get_toc() == [[1, "Primo", 1], [1, "Quarto", 3]] and doc.metadata["title"] == "Titolo"
    raw = _raw_text(out).lower()
    assert "segreto2" not in raw and b"SEGRETO2".hex() not in raw


def test_reorder_and_extract_keep_outline():
    doc = _open(pdfedit.reorder_pages(_structured(), [4, 3, 2, 1]))
    assert doc[0].get_text().strip() == "SEGRETO4"
    assert sorted(doc.get_toc()) == [[1, "Primo", 4], [1, "Quarto", 1], [1, "Secondo", 3]]
    doc = _open(pdfedit.extract_pages(_structured(), [4, 1]))
    assert [p.get_text().strip() for p in doc] == ["SEGRETO4", "SEGRETO1"]


@pytest.mark.parametrize("text, expected", [
    ("", [1, 2, 3, 4, 5]), ("all", [1, 2, 3, 4, 5]), ("1-3, 5", [1, 2, 3, 5]), ("4-", [4, 5]),
    ("-2", [1, 2]), ("5-3", [5, 4, 3]), ("1 – 2;4", [1, 2, 4]),
])
def test_page_ranges(text, expected):
    assert pdfedit.parse_pages(text, 5) == expected


@pytest.mark.parametrize("text", ["0", "6", "1-9", "a", "1--3", "-"])
def test_page_ranges_refused(text):
    with pytest.raises(UserError):
        pdfedit.parse_pages(text, 5)


def test_range_error_is_translated():
    response = client.post("/api/pdf-edit", files={"file": ("a.pdf", _doc("x").tobytes())},
                           data={"action": "delete", "pages": "1-9"}, headers={"X-VersoCon-Lang": "de"})
    assert response.status_code == 400 and response.json()["detail"] == "Seite 9 gibt es nicht: Das PDF hat 1."


# ── text in every alphabet ───────────────────────────────────────────────────

ALPHABETS = ["Prezzo € 10 “ok” – 5 ™", "Zażółć gęślą jaźń", "Ελληνικά", "Привет", "合同保密", "契約書カタカナ", "계약"]


@pytest.mark.parametrize("text", ALPHABETS)
def test_written_text_is_never_replaced(text):
    data = _doc("base").tobytes()
    outputs = [
        pdfedit.watermark_text(data, text, font_size=24),
        pdfedit.add_text(data, 1, text, 10, 40),
        pdfedit.add_stamp(data, 1, text, 20, 40, 60, 12),
        pdfedit.header_footer(data, header=text),
        pdfedit.number_pages(data, prefix=text, digits=1),
        pdfedit.find_replace(data, "base", text),
    ]
    for out in outputs:
        assert text in " ".join(_open(out)[0].get_text().split())
        assert len(out) < 400_000, "the font must be reduced to the characters used"


def test_missing_glyphs_are_reported():
    with pytest.raises(UserError) as error:
        pdfedit.add_text(_doc("x").tobytes(), 1, "ciao 😀", 10, 10)
    assert error.value.key == "err.font_missing" and "😀" in error.value.params["chars"]


@pytest.mark.parametrize("position", ["tl", "tc", "tr", "bl", "bc", "br"])
def test_numbers_respect_the_margin_on_every_side(position):
    out = _open(pdfedit.number_pages(pymupdf.open("pdf", _blank()).tobytes(), position=position, margin=36))
    box = pymupdf.Rect(out[0].get_text("words")[0][:4])
    assert box.x0 >= 35.5 and box.x1 <= out[0].rect.width - 35.5


def _blank():
    doc = pymupdf.open()
    doc.new_page()
    return doc.tobytes()


def test_longer_replacement_does_not_cover_the_next_word():
    out = _open(pdfedit.find_replace(_doc("Ugo paga oggi").tobytes(), "Ugo", "Massimiliano"))[0]
    words = {w[4]: w for w in out.get_text("words")}
    assert words["Massimiliano"][2] <= words["paga"][0] + 0.5


# ── forms, locked files ──────────────────────────────────────────────────────

def _form():
    doc = pymupdf.open()
    kinds = [("ok", pymupdf.PDF_WIDGET_TYPE_CHECKBOX), ("nome", pymupdf.PDF_WIDGET_TYPE_TEXT),
             ("scelta", pymupdf.PDF_WIDGET_TYPE_COMBOBOX)]
    for number in range(2):
        page = doc.new_page()
        for i, (name, kind) in enumerate(kinds):
            if number and name != "nome":
                continue
            w = pymupdf.Widget()
            w.field_name, w.field_type = name, kind
            w.rect = pymupdf.Rect(60, 60 + i * 40, 220, 80 + i * 40)
            if name == "scelta":
                w.choice_values, w.field_value = ["Uno", "Due"], "Uno"
            page.add_widget(w)
    return doc.tobytes()


def test_form_lists_each_field_once_with_its_options():
    fields = {f["name"]: f for f in pdfedit.form_fields(_form())}
    assert len(fields) == 3 and fields["ok"]["type"] == "checkbox"
    assert fields["scelta"]["options"] == [["Uno", "Uno"], ["Due", "Due"]]


def test_form_fills_checkboxes_choices_and_repeated_fields():
    doc = _open(pdfedit.fill_form(_form(), {"ok": True, "nome": "Anna", "scelta": "Due"}))
    values = [(p.number, w.field_name, w.field_value) for p in doc for w in p.widgets()]
    assert (0, "ok", "Yes") in values and (0, "scelta", "Due") in values
    assert (0, "nome", "Anna") in values and (1, "nome", "Anna") in values
    doc = _open(pdfedit.fill_form(doc.tobytes(), {"ok": False}))
    assert next(w.field_value for w in doc[0].widgets() if w.field_name == "ok") == "Off"


def test_locked_pdf_explains_what_to_do():
    data = pdfedit.protect(_doc("x").tobytes(), "pw")
    with pytest.raises(LockedPdfError):
        pdfedit.rotate_pages(data, [1], 90)
    response = client.post("/api/pdf-edit", files={"file": ("a.pdf", data)},
                           data={"action": "rotate"}, headers={"X-VersoCon-Lang": "en"})
    assert response.status_code == 400 and "Remove password" in response.json()["detail"]


def test_ink_marks_on_several_pages():
    strokes = json.dumps({"1": [[[10, 10], [20, 20]]], "2": [[[30, 30]]]})
    out = _open(_result(_edit(_doc("a", "b").tobytes(), action="ink", ink_strokes=strokes)))
    assert [len(list(p.annots())) for p in out] == [1, 1]
