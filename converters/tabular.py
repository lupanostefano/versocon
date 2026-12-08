"""Bounded CSV and XLSX conversion without evaluating spreadsheet formulas."""

import csv
import io
import zipfile
from contextlib import contextmanager
from itertools import islice

from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
import pymupdf

MAX_BYTES = 12 * 1024 * 1024
MAX_EXPANDED_BYTES = 64 * 1024 * 1024
MAX_ROWS = 100_000
MAX_COLUMNS = 512
MAX_CELLS = 500_000
MAX_CELL_LENGTH = 32_767
PREVIEW_ROWS = 12
PREVIEW_COLUMNS = 12
MAX_PDF_TABLES = 20
# La ricerca delle tabelle di PyMuPDF non ha un tempo massimo e cresce più che
# linearmente: con la griglia (un PDF da 88 KB con 400x400 righe la tiene
# occupata per minuti) e con il quadrato dei disegni separati che deve unire
# (20.000 trattini: 31 s). Si misurano entrambi e si rifiuta prima.
MAX_PDF_PATHS = 8_000
MAX_PDF_SEGMENTS = 20_000
MAX_PDF_GRID_CELLS = 6_000
DELIMITERS = {"comma": ",", "semicolon": ";", "tab": "\t"}
ENCODINGS = {"utf8": "utf-8-sig", "windows1252": "cp1252"}


class TabularError(ValueError):
    """Conversion failure carrying a localization key."""


def _validate_workbook(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = archive.infolist()
        if len(members) > 2048 or sum(m.file_size for m in members) > MAX_EXPANDED_BYTES:
            raise TabularError("table.limit")
        names = {m.filename for m in members}
        if len(names) != len(members) or "xl/workbook.xml" not in names:
            raise TabularError("table.invalid")
        if any(m.flag_bits & 1 for m in members):
            raise TabularError("table.invalid")


@contextmanager
def source_rows(data, source, delimiter, encoding, sheet):
    if source == "csv":
        try:
            contents = data.decode(ENCODINGS[encoding])
        except UnicodeDecodeError as error:
            raise TabularError("table.invalid_encoding") from error
        yield csv.reader(io.StringIO(contents, newline=""), delimiter=DELIMITERS[delimiter], strict=True), None
        return

    _validate_workbook(data)
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    try:
        if not 1 <= sheet <= len(book.worksheets):
            raise TabularError("table.sheet_missing")
        worksheet = book.worksheets[sheet - 1]
        if (worksheet.max_row or 0) > MAX_ROWS or (worksheet.max_column or 0) > MAX_COLUMNS:
            raise TabularError("table.limit")
        # Ignore the supplied dimensions when iterating so poorly produced XLSX
        # files with too-small bounds still export all of their actual cells.
        worksheet.reset_dimensions()
        yield worksheet.iter_rows(values_only=True), worksheet.title
    finally:
        book.close()


def _bounded_rows(rows):
    cells = 0
    for row_number, row in enumerate(rows, start=1):
        cells += len(row)
        if row_number > MAX_ROWS or len(row) > MAX_COLUMNS or cells > MAX_CELLS:
            raise TabularError("table.limit")
        if any(isinstance(value, str) and len(value) > MAX_CELL_LENGTH for value in row):
            raise TabularError("table.limit")
        yield row


def _csv_value(value):
    if isinstance(value, str) and (
        value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@"))
    ):
        return "'" + value
    return value


def _preview_rows(rows, label=None, *, csv_export=False):
    sample = list(islice(_bounded_rows(rows), PREVIEW_ROWS + 1))
    raw = [row[:PREVIEW_COLUMNS] for row in sample[:PREVIEW_ROWS]]
    display = [[str(value) if value is not None else "" for value in row] for row in raw]
    result = {
        "sheet": label,
        "rows": [[value[:240] for value in row] for row in display],
        "truncated": (len(sample) > PREVIEW_ROWS or any(len(row) > PREVIEW_COLUMNS for row in sample)
                      or any(len(value) > 240 for row in display for value in row)),
    }
    if csv_export:
        protected = []
        for i, row in enumerate(raw):
            for j, value in enumerate(row):
                exported = _csv_value(value)
                if exported != value:
                    protected.append({"row": i, "column": j, "before": display[i][j][:240]})
                    result["rows"][i][j] = exported[:240]
        if protected:
            result["protected_cells"] = protected
    return result


def _ruled_grid_cells(page):
    """Stima per eccesso le celle che `find_tables` dovrebbe ricostruire:
    coordinate distinte dei tratti orizzontali x coordinate dei verticali."""
    xs, ys, segments = set(), set(), 0
    paths = page.get_cdrawings()
    if len(paths) > MAX_PDF_PATHS:
        return MAX_PDF_GRID_CELLS + 1
    for path in paths:
        for item in path.get("items", ()):
            segments += 1
            if segments > MAX_PDF_SEGMENTS:
                return MAX_PDF_GRID_CELLS + 1
            kind = item[0]
            if kind == "l":
                (x0, y0), (x1, y1) = item[1], item[2]
                if abs(y1 - y0) < 1:
                    ys.add(round(y0))
                elif abs(x1 - x0) < 1:
                    xs.add(round(x0))
            elif kind in ("re", "qu"):
                r = pymupdf.Rect(item[1]) if kind == "re" else pymupdf.Quad(item[1]).rect
                xs.update((round(r.x0), round(r.x1)))
                ys.update((round(r.y0), round(r.y1)))
    return max(len(xs) - 1, 0) * max(len(ys) - 1, 0)


def _pdf_tables(data, number):
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        if pdf.needs_pass:
            raise TabularError("table.invalid")
        if not 1 <= number <= len(pdf):
            raise TabularError("table.page_missing")
        page = pdf[number - 1]
        if _ruled_grid_cells(page) > MAX_PDF_GRID_CELLS:
            raise TabularError("table.limit")
        tables = []
        cells = 0
        # A ruled digital table has real text and vector borders. Scanned pages
        # and layouts without detected rows are reported without a blank export.
        for table in page.find_tables(strategy="lines_strict").tables:
            cells += table.row_count * table.col_count
            if len(tables) >= MAX_PDF_TABLES or cells > MAX_CELLS:
                raise TabularError("table.limit")
            values = list(_bounded_rows(table.extract()))
            if not any((value or "").strip() for row in values for value in row):
                continue
            tables.append(values)
        if not tables:
            raise TabularError("table.no_pdf_tables")
        return tables


def preview(data, source, delimiter, encoding, sheet, page):
    if source == "pdf":
        tables = _pdf_tables(data, page)
        return {**_preview_rows(tables[0]), "table_count": len(tables)}
    with source_rows(data, source, delimiter, encoding, sheet) as (rows, label):
        return _preview_rows(rows, label, csv_export=source == "xlsx")


def _write_xlsx(sheets):
    book = Workbook(write_only=True)
    output = io.BytesIO()
    try:
        for name, rows in sheets:
            worksheet = book.create_sheet(name)
            for row in rows:
                cells = []
                for value in row:
                    cell = WriteOnlyCell(worksheet, value=value)
                    cell.data_type = "s"
                    cells.append(cell)
                worksheet.append(cells)
        book.save(output)
    finally:
        book.close()
    return output.getvalue()


def convert(data, source, delimiter, encoding, sheet, page):
    if source == "pdf":
        sheets = [(f"Table {i}", table) for i, table in enumerate(_pdf_tables(data, page), 1)]
        return _write_xlsx(sheets), "xlsx"
    with source_rows(data, source, delimiter, encoding, sheet) as (rows, _):
        if source == "xlsx":
            text = io.StringIO(newline="")
            writer = csv.writer(text, delimiter=DELIMITERS[delimiter])
            for row in _bounded_rows(rows):
                writer.writerow(_csv_value(value) for value in row)
                if text.tell() > MAX_EXPANDED_BYTES:
                    raise TabularError("table.limit")
            output = text.getvalue().encode("utf-8-sig")
            if len(output) > MAX_EXPANDED_BYTES:
                raise TabularError("table.limit")
            return output, "csv"

        # Validate before opening a write-only XML stream. Close/save that stream
        # even when an unsupported XML character is found in a CSV cell.
        values = list(_bounded_rows(rows))
        if any(any((ord(c) < 32 and c not in "\t\n\r") or c in "\ufffe\uffff" for c in value)
               for row in values for value in row):
            raise TabularError("table.invalid")
        return _write_xlsx([("CSV", values)]), "xlsx"
