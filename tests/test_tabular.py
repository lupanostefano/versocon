import csv
import io
import zipfile

import pytest
import pymupdf
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from app import main
from converters import tabular


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "OUT_DIR", tmp_path)
    return TestClient(main.app, headers={"X-VersoCon-Lang": "en"})


def post(client, name, data, **options):
    return client.post("/api/convert-table", files={"file": (name, data)}, data=options)


def test_csv_preview_and_xlsx_preserve_text(client):
    data = 'id;nome;note\r\n00123;Caffè;"prima\nseconda"\r\n00009;€12;=1+1'.encode("cp1252")
    options = {"delimiter": "semicolon", "encoding": "windows1252"}
    preview = post(client, "Rapporti – 日本語.csv", data, preview_only="true", **options)
    assert preview.status_code == 200
    assert preview.json()["rows"][1] == ["00123", "Caffè", "prima\nseconda"]
    result = post(client, "Rapporti – 日本語.csv", data, **options).json()["results"][0]
    assert "path" not in result
    book = load_workbook(io.BytesIO(client.get(result["download"]).content))
    try:
        assert book.active["A2"].value == "00123"
        assert book.active["B3"].value == "€12"
        assert book.active["C3"].value == "=1+1"
        assert book.active["C3"].data_type == "s"
    finally:
        book.close()


def test_xlsx_selected_sheet_and_formula_safe_csv(client):
    original = Workbook()
    original.active.append(["wrong sheet"])
    second = original.create_sheet("Budget")
    second.append(["=1+1", "plain", -45])
    second["A1"].data_type = "s"
    source = io.BytesIO()
    original.save(source)
    original.close()

    args = (client, "bilancio.xlsx", source.getvalue())
    preview = post(*args, sheet=2, preview_only="true")
    assert preview.json() == {
        "sheet": "Budget", "rows": [["'=1+1", "plain", "-45"]], "truncated": False,
        "protected_cells": [{"row": 0, "column": 0, "before": "=1+1"}],
    }
    result = post(*args, sheet=2, delimiter="tab").json()["results"][0]
    csv_payload = client.get(result["download"]).content.decode("utf-8-sig")
    assert list(csv.reader(io.StringIO(csv_payload), delimiter="\t")) == [["'=1+1", "plain", "-45"]]
    assert post(*args, sheet=3).status_code == 400


@pytest.mark.parametrize("name,data", [("bad.xlsx", b"not an archive"), ("bad.csv", b'"open'), ("image.png", b"data")])
def test_invalid_files_do_not_publish_outputs(client, tmp_path, name, data):
    assert post(client, name, data).status_code == 400
    assert list(tmp_path.iterdir()) == []


def test_expanded_workbook_limit_before_xml_parsing(client, monkeypatch):
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/workbook.xml", " " * 513)
    monkeypatch.setattr(tabular, "MAX_EXPANDED_BYTES", 512)
    response = post(client, "too-large.xlsx", bio.getvalue())
    assert response.status_code == 400
    assert response.json()["detail"] == "The sheet exceeds the conversion limits."


def test_pdf_exports_tables_from_selected_page(client):
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((45, 70), "No table on this page")
        page = pdf.new_page()
        for top, value in [(70, "00123"), (250, "00456")]:
            for x in (45, 155, 265):
                page.draw_line((x, top), (x, top + 64))
            for y in (top, top + 32, top + 64):
                page.draw_line((45, y), (265, y))
            page.insert_text((55, top + 21), "Identifier")
            page.insert_text((165, top + 21), "Product")
            page.insert_text((55, top + 53), value)
            page.insert_text((165, top + 53), "Notebook")
        data = pdf.tobytes()

    assert post(client, "table.pdf", data, page=1).status_code == 400
    preview = post(client, "table.pdf", data, page=2, preview_only="true")
    assert preview.status_code == 200 and preview.json()["rows"][1] == ["00123", "Notebook"]
    assert preview.json()["table_count"] == 2
    response = post(client, "table.pdf", data, page=2)
    assert response.status_code == 200
    result = response.json()["results"][0]
    workbook = load_workbook(io.BytesIO(client.get(result["download"]).content))
    try:
        assert workbook.sheetnames == ["Table 1", "Table 2"]
        assert workbook["Table 1"]["A2"].value == "00123"
        assert workbook["Table 2"]["A2"].value == "00456"
    finally:
        workbook.close()
