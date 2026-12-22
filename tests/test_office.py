import io
import sys
import zipfile

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app import main
from converters import cad, office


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


def test_frozen_windows_uses_bundled_document_engines_with_stale_selections(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setenv("VERSOCON_OFFICE_CMD", str(tmp_path / "previous" / "soffice.com"))
    monkeypatch.setenv("VERSOCON_DWG2DXF", str(tmp_path / "previous" / "dwg2dxf.exe"))
    office_binary = tmp_path / "libreoffice" / "program" / "soffice.com"
    dwg_binary = tmp_path / "libredwg" / "dwg2dxf.exe"
    for binary in (office_binary, dwg_binary, dwg_binary.with_name("dwgread.exe")):
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.touch()

    assert office.engine_path() == office_binary.resolve()
    assert cad.engine_path() == dwg_binary.resolve()
    assert office.engine_path(str(tmp_path / "missing" / "soffice.com")) is None
    assert cad.engine_path(str(tmp_path / "missing" / "dwg2dxf.exe")) is None


@pytest.mark.parametrize("filename,source_kind, status", [
    ("wrong.xlsx", "document", 400),
    ("false.docx", "text", 400),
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


_RELATIONSHIPS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _with_parts(docx, parts):
    payload = io.BytesIO()
    with zipfile.ZipFile(docx) as original, zipfile.ZipFile(payload, "w") as modified:
        for name in original.namelist():
            modified.writestr(name, original.read(name))
        for name, data in parts.items():
            modified.writestr(name, data)
    return payload.getvalue()


def _relationships(*entries):
    rows = "".join(f'<Relationship Id="r{i}" Type="{_RELATIONSHIPS}/{kind}" Target="{target}" TargetMode="{mode}"/>'
                   for i, (kind, target, mode) in enumerate(entries))
    return f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rows}</Relationships>'


def test_external_resources_are_detached_and_links_kept(office_docx):
    data = _with_parts(office_docx, {
        "word/_rels/document.xml.rels": _relationships(
            ("image", "https://example.invalid/track.png", "External"),
            ("image", r"file://///server/share/x.png", "External"),
            ("hyperlink", "https://example.com/page", "External"),
            ("hyperlink", "file://server/share", "External"),
            ("package", "embeddings/Foglio.xlsx", "Internal")),
        "word/_rels/settings.xml.rels": _relationships(("attachedTemplate", "file:///C:/x/Normal.dotm", "External")),
        "word/embeddings/Foglio.xlsx": b"PK",
    })
    safe, detached = office._safe_package(data, ".docx")
    assert detached == 2
    with zipfile.ZipFile(io.BytesIO(safe)) as package:
        text = "".join(package.read(name).decode() for name in package.namelist() if name.endswith(".rels"))
        assert package.read("word/embeddings/Foglio.xlsx") == b"PK"
    assert "example.invalid" not in text and "server" not in text and "Normal.dotm" not in text
    assert "https://example.com/page" in text


@pytest.mark.parametrize("parts", [{"word/vbaProject.bin": b"x"}, {"word/activeX/activeX1.xml": "<x/>"}])
def test_macros_and_controls_are_refused(office_docx, parts):
    with pytest.raises(office.OfficeError, match="office.linked"):
        office._safe_package(_with_parts(office_docx, parts), ".docx")


@pytest.mark.parametrize("name,data", [
    ("a.doc", b"plain"), ("a.odt", b"PK\x03\x04broken"), ("a.rtf", b"<html>"), ("a.exe", b"MZ")])
def test_other_formats_are_checked_by_content(client, monkeypatch, office_docx, name, data):
    monkeypatch.setattr(office, "engine_path", lambda: office_docx)
    monkeypatch.setattr(office, "_run", lambda *_: pytest.fail("The engine started for rejected input"))
    assert client.post("/api/office-to-pdf", files={"file": (name, data)}).status_code == 400


def test_password_protected_document_is_explained(client, monkeypatch, office_docx):
    monkeypatch.setattr(office, "engine_path", lambda: office_docx)
    response = client.post("/api/office-to-pdf", files={"file": ("a.docx", office._OLE + b"\0" * 600)})
    assert response.status_code == 400 and "password" in response.json()["detail"]


def test_real_engine_converts_linked_docx_and_rtf(client, office_docx):
    if office.engine_path() is None:
        pytest.skip("Set VERSOCON_OFFICE_CMD to exercise real Office conversion")
    data = _with_parts(office_docx, {"word/_rels/document.xml.rels": _relationships(
        ("image", "https://example.invalid/a.png", "External"))})
    linked = client.post("/api/office-to-pdf", files={"file": ("a.docx", data)})
    assert linked.status_code == 200, linked.text
    assert "1 items" in linked.json()["results"][0]["warning"]
    rich = client.post("/api/office-to-pdf", files={"file": ("a.rtf", rb"{\rtf1 Rich text\par}")})
    assert rich.status_code == 200, rich.text
