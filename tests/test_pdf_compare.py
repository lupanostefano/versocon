import pymupdf
from fastapi.testclient import TestClient

from app.main import app
from converters.pdfedit import compare_text


def make_pdf(*texts, password=""):
    with pymupdf.open() as doc:
        for text in texts:
            page = doc.new_page()
            if text:
                page.insert_text((50, 80), text)
        if password:
            return doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw="owner")
        return doc.tobytes()


def test_alignment_preserves_matching_pages_after_an_insertion():
    original = make_pdf("Cover", "Terms", "Old amount", "Appendix", "Remove me")
    revised = make_pdf("Cover", "Inserted summary", "Terms", "New amount", "Appendix")
    result = compare_text(original, revised)
    assert result["old_pages"] == result["new_pages"] == 5
    assert [(r["status"], r["old_page"], r["new_page"]) for r in result["changes"]] == [
        ("added", None, 2), ("changed", 3, 4), ("removed", 5, None),
    ]
    assert result["changes"][1]["before"] == "Old amount"
    assert result["changes"][1]["after"] == "New amount"


def test_identical_searchable_text_and_unassessed_pages():
    assert compare_text(make_pdf("A   B"), make_pdf("A B"))["changes"] == []
    assert compare_text(make_pdf(""), make_pdf(""))["changes"][0]["status"] == "unassessed"


def test_compare_endpoint_rejects_encrypted_and_invalid_input():
    client = TestClient(app)
    original = ("Original.pdf", make_pdf("Original"))
    for revised in (("Revision.pdf", make_pdf("Revised", password="secret")),
                    ("Revision.pdf", b"not a PDF"), ("Revision.txt", make_pdf("Unexpected"))):
        assert client.post("/api/pdf-compare", files={"original": original, "revised": revised}).status_code == 400
