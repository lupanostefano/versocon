import io
import sys
import zipfile

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app import main
from converters import office


@pytest.fixture
def client(monkeypatch, tmp_path):
    output = tmp_path / "output"
    output.mkdir()
    monkeypatch.setattr(main, "OUT_DIR", output)
    return TestClient(main.app, headers={"X-VersoCon-Lang": "en"})


def test_office_http_reports_missing_engine(client, office_docx, monkeypatch):
    monkeypatch.delenv("VERSOCON_OFFICE_CMD", raising=False)
    assert client.get("/api/office-engine").json() == {"available": False}
    response = client.post("/api/office-to-pdf", files={"file": (office_docx.name, office_docx.read_bytes())})
    assert response.status_code == 501
    assert "LibreOffice" in response.json()["detail"]
    assert not list(main.OUT_DIR.iterdir())


@pytest.mark.parametrize("filename,source_kind, status", [
    ("wrong.xlsx", "document", 400),
    ("false.docx", "text", 400),
    ("linked.docx", "linked", 400),
    ("huge.docx", "huge", 413),
])
def test_office_http_rejects_bad_input_without_starting_engine(
    client, office_docx, monkeypatch, filename, source_kind, status
):
    monkeypatch.setattr(office, "engine_path", lambda: office_docx)
    monkeypatch.setattr(office, "_run", lambda *_: pytest.fail("The engine started for rejected input"))
    data = office_docx.read_bytes()
    if source_kind == "text":
        data = b"plain text"
    if source_kind == "huge":
        monkeypatch.setattr(office, "MAX_BYTES", 128)
    if source_kind == "linked":
        payload = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as original, zipfile.ZipFile(payload, "w") as modified:
            for name in original.namelist():
                modified.writestr(name, original.read(name))
            modified.writestr("word/_rels/document.xml.rels", """
                <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
                  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
                                Target="https://example.invalid/fixture.png" TargetMode="External"/>
                </Relationships>""")
        data = payload.getvalue()
    response = client.post("/api/office-to-pdf", files={"file": (filename, data)})
    assert response.status_code == status
    assert not list(main.OUT_DIR.iterdir())


def test_office_timeout_terminates_process(monkeypatch, tmp_path):
    monkeypatch.setattr(office, "TIMEOUT_SECONDS", 0.3)
    with pytest.raises(office.OfficeError, match="office.timeout"):
        office._run([sys.executable, "-c", "import time; time.sleep(20)"], tmp_path)


def test_office_http_converts_real_docx_and_downloads_both_pages(client, office_docx):
    if office.engine_path() is None:
        pytest.skip("Set VERSOCON_OFFICE_CMD to exercise real Office conversion")
    original = office_docx.read_bytes()
    response = client.post("/api/office-to-pdf", files={"file": (office_docx.name, original)})
    assert response.status_code == 200, response.text
    result = response.json()["results"][0]
    assert result["src"] == office_docx.name
    assert "path" not in result
    downloaded = client.get(result["download"])
    assert downloaded.status_code == 200
    assert len(downloaded.content) == result["size"]
    with pymupdf.open(stream=downloaded.content, filetype="pdf") as pdf:
        assert [page.get_text().strip() for page in pdf] == ["Office first page", "Office second page"]
    assert office_docx.read_bytes() == original
