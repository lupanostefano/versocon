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


def _sheet(client, response):
    assert response.status_code == 200, response.text
    result = response.json()["results"][0]
    book = load_workbook(io.BytesIO(client.get(result["download"]).content))
    return [[cell.value for cell in row] for row in book.worksheets[0].iter_rows()], result


@pytest.mark.parametrize("data", [
    "nome;prezzo\nCaffè;1,50\nPane, latte;1.234,56".encode("cp1252"),
    "nome\tprezzo\nCaffè\t1,50\nPane, latte\t1.234,56".encode("utf-16"),
    'nome,prezzo\nCaffè,1.50\n"Pane, latte","1,234.56"'.encode(),
])
def test_csv_format_is_detected(client, data):
    rows, _ = _sheet(client, post(client, "a.csv", data, delimiter="auto", encoding="auto", numbers="true"))
    assert rows == [["nome", "prezzo"], ["Caffè", 1.5], ["Pane, latte", 1234.56]]


def test_numbers_and_dates_only_when_they_are_certain(client):
    data = ("cap,quantità,iban,ambiguo,data,giorno,forse\n"
            "00184,12,12345678901234567890,1.234,2026-12-22,22/12/2026,03/04/2026\n"
            "20121,-7,12345678901234567891,5.678,2026-01-02,01/02/2026,05/06/2026")
    rows, _ = _sheet(client, post(client, "a.csv", data.encode(), delimiter="auto", encoding="auto", numbers="true"))
    first = rows[1]
    assert first[:4] == ["00184", 12, "12345678901234567890", "1.234"]
    assert first[4].date().isoformat() == first[5].date().isoformat() == "2026-12-22"
    assert rows[2][5].date().isoformat() == "2026-02-01"
    assert first[6] == "03/04/2026"


def test_xlsx_to_csv_writes_dates_and_decimals_for_the_reader(client):
    import datetime
    book = Workbook()
    book.active.append([datetime.datetime(2026, 12, 22), 3.5, 10.0, True])
    book.save(raw := io.BytesIO())
    italian = client.post("/api/convert-table", files={"file": ("a.xlsx", raw.getvalue())},
                          data={"delimiter": "auto"}, headers={"X-VersoCon-Lang": "it"}).json()["results"][0]
    assert client.get(italian["download"]).text.lstrip("\ufeff").strip() == "2026-12-22;3,5;10;TRUE"
    english = post(client, "a.xlsx", raw.getvalue(), delimiter="auto").json()["results"][0]
    assert client.get(english["download"]).text.lstrip("\ufeff").strip() == "2026-12-22,3.5,10,TRUE"


def test_formulas_never_calculated_are_reported(client):
    book = Workbook()
    book.active.append([1, 2, "=A1+B1"])
    book.save(raw := io.BytesIO())
    result = post(client, "a.xlsx", raw.getvalue()).json()["results"][0]
    assert "1 formulas" in result["warning"]


def test_every_pdf_page_is_searched_when_none_is_given(client):
    with pymupdf.open() as pdf:
        for value in ("10", "20"):
            page = pdf.new_page()
            for x in (45, 155, 265):
                page.draw_line((x, 70), (x, 134))
            for y in (70, 102, 134):
                page.draw_line((45, y), (265, y))
            for x, y, text in ((55, 91, "Voce"), (165, 91, "Euro"), (55, 123, "Totale"), (165, 123, value)):
                page.insert_text((x, y), text)
        data = pdf.tobytes()
    response = post(client, "t.pdf", data, page="all", numbers="true")
    book = load_workbook(io.BytesIO(client.get(response.json()["results"][0]["download"]).content))
    assert book.sheetnames == ["P1 Table 1", "P2 Table 2"]
    assert [sheet["B2"].value for sheet in book] == [10, 20]
