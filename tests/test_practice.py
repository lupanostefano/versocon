"""The made-up document of the guided tour."""
import json
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.main import app

I18N = Path(__file__).resolve().parent.parent / "static" / "i18n"


@pytest.mark.parametrize("lang", ["it", "en", "es", "fr", "de", "pt", "zh", "ja"])
def test_practice_document_in_every_language(lang):
    response = TestClient(app).get("/api/practice-pdf", headers={"X-VersoCon-Lang": lang})
    assert response.status_code == 200
    texts = json.loads((I18N / f"{lang}.json").read_text(encoding="utf-8"))
    with pymupdf.open(stream=response.content) as doc:
        assert doc.page_count == 3
        assert texts["practice.title"] in doc[0].get_text()
        assert texts["practice.secret"] in doc[1].get_text()
        for page in doc:
            for block in page.get_text("blocks"):
                assert block[2] < page.rect.width - 20, block
