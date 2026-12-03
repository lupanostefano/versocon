"""Verify what the PDF cleanup removes and what keeps working in the copy."""
import pymupdf
import pytest
from fastapi.testclient import TestClient

from app import main
from converters import pdfedit


@pytest.fixture()
def review_pdf():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 90), "Visible text")
        page.insert_text((72, 120), "Searchable OCR", render_mode=3)
        page.add_text_annot((100, 145), "PRIVATE_REVIEW_NOTE")
        page.add_file_annot((125, 172), b"PRIVATE_PAGE_ATTACHMENT", "page-secret.txt")
        widget = pymupdf.Widget()
        widget.field_name = "customer"
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        widget.field_value = "Mary"
        widget.rect = pymupdf.Rect(72, 230, 160, 260)
        page.add_widget(widget)
        page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 300, 160, 320),
                          "uri": "https://example.com"})
        page.add_redact_annot(pymupdf.Rect(380, 330, 410, 350))
        doc.embfile_add("doc-secret.txt", b"PRIVATE_DOCUMENT_ATTACHMENT")
        doc.set_metadata({"author": "PRIVATE_AUTHOR"})
        doc.set_xml_metadata("<meta>PRIVATE_XMP</meta>")
        return doc.tobytes()


def test_cleanup_preserves_page_pixels_ocr_forms_and_other_categories(review_pdf):
    assert pdfedit.inspect_cleanup(review_pdf) == {"metadata": 2, "attachments": 2, "annotations": 1}
    clean = pdfedit.cleanup_hidden_data(review_pdf, metadata=True, attachments=True, annotations=False)
    with pymupdf.open(stream=clean) as out, pymupdf.open(stream=review_pdf) as original:
        assert pdfedit.inspect_cleanup(clean) == {"metadata": 0, "attachments": 0, "annotations": 1}
        assert out[0].get_pixmap(annots=False).samples == original[0].get_pixmap(annots=False).samples
        assert out[0].get_text() == original[0].get_text()
        assert "Searchable OCR" in out[0].get_text()
        assert next(out[0].widgets()).field_value == "Mary"
        assert out[0].get_links()[0]["uri"] == "https://example.com"
        assert any(annot.type[1] == "Redact" for annot in out[0].annots())
        for marker in (b"PRIVATE_AUTHOR", b"PRIVATE_XMP", b"PRIVATE_PAGE_ATTACHMENT",
                       b"PRIVATE_DOCUMENT_ATTACHMENT", b"page-secret.txt", b"doc-secret.txt"):
            assert marker not in clean
            assert all(marker not in (out.xref_stream(xref) or b"") for xref in range(1, out.xref_length()))


def test_options_cleanup_only_review_annotations(review_pdf):
    clean = pdfedit.cleanup_hidden_data(review_pdf, metadata=False, attachments=False, annotations=True)
    assert pdfedit.inspect_cleanup(clean) == {"metadata": 2, "attachments": 2, "annotations": 0}
    with pymupdf.open(stream=clean) as doc:
        assert any(annot.type[1] == "Redact" for annot in doc[0].annots())
        assert all("PRIVATE_REVIEW_NOTE" not in doc.xref_object(x) for x in range(1, doc.xref_length()))


@pytest.mark.parametrize("user_password", ["", "user-secret"])
def test_cleanup_rejects_both_kinds_of_encryption(review_pdf, user_password):
    with pymupdf.open(stream=review_pdf) as doc:
        encrypted = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256,
                                owner_pw="owner-secret", user_pw=user_password)
    client = TestClient(main.app)
    for route in ("/api/pdf-cleanup-info", "/api/pdf-edit"):
        response = client.post(route, data={"action": "cleanup"}, files={"file": ("a.pdf", encrypted)})
        assert response.status_code == 400
        assert "protezion" in response.json()["detail"] or "Unlock" in response.json()["detail"]


def test_owner_only_pdf_can_be_prepared_with_its_owner_password(review_pdf):
    with pymupdf.open(stream=review_pdf) as doc:
        encrypted = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256,
                                owner_pw="owner-secret", user_pw="")
    for password in ("", "wrong-password"):
        with pytest.raises(pdfedit.PasswordError):
            pdfedit.unprotect(encrypted, password)
    unlocked = pdfedit.unprotect(encrypted, "owner-secret")
    assert pdfedit.inspect_cleanup(unlocked) == {"metadata": 2, "attachments": 2, "annotations": 1}


def test_cleanup_endpoint_bounds_and_download(review_pdf, monkeypatch, tmp_path):
    monkeypatch.setattr(main, "OUT_DIR", tmp_path)
    client = TestClient(main.app)
    files = {"file": ("Révision, #2.pdf", review_pdf, "application/pdf")}
    assert client.post("/api/pdf-cleanup-info", files=files).json() == {
        "metadata": 2, "attachments": 2, "annotations": 1,
    }
    result = client.post("/api/pdf-edit", data={"action": "cleanup", "cleanup_annotations": "true"}, files=files)
    assert result.status_code == 200, result.text
    entry = result.json()["results"][0]
    assert entry["name"] == "Révision, #2_clean.pdf"
    download = client.get(entry["download"])
    assert download.status_code == 200
    assert pdfedit.inspect_cleanup(download.content) == {"metadata": 0, "attachments": 0, "annotations": 0}
    assert client.post("/api/pdf-edit", data={"action": "cleanup", "cleanup_metadata": "false",
                                               "cleanup_attachments": "false"}, files=files).status_code == 400
    monkeypatch.setattr(main.toolconv, "MAX_DOC_BYTES", len(review_pdf) - 1)
    for route in ("/api/pdf-cleanup-info", "/api/pdf-edit", "/api/pdf-edit-preview"):
        assert client.post(route, data={"action": "cleanup"}, files=files).status_code == 400
