"""Bounded CSV and XLSX conversion without evaluating spreadsheet formulas."""

import csv
import io
import re
import zipfile
from contextlib import contextmanager
from datetime import date, datetime, time
from itertools import islice

from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.utils import get_column_letter
import pymupdf

from .errors import UserError
from .pdfdoc import open_pdf
from .pdfedit import parse_pages

MAX_BYTES = 50 * 1024 * 1024
MAX_EXPANDED_BYTES = 256 * 1024 * 1024
MAX_ROWS = 1_048_576  # il massimo di un foglio Excel
MAX_COLUMNS = 4096
MAX_CELLS = 2_000_000
MAX_CELL_LENGTH = 32_767
PREVIEW_ROWS = 12
PREVIEW_COLUMNS = 12
MAX_PDF_TABLES = 100
MAX_PDF_PAGES = 100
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


def _decode(data, encoding):
    if encoding != "auto":
        try:
            return data.decode(ENCODINGS[encoding])
        except UnicodeDecodeError as error:
            raise TabularError("table.invalid_encoding") from error
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        candidates = ("utf-16",)
    else:
        candidates = ("utf-8-sig", "cp1252")
    for name in candidates:
        try:
            return data.decode(name)
        except UnicodeDecodeError:
            continue
    raise TabularError("table.invalid_encoding")


def detect_delimiter(text):
    """Separatore che divide le prime righe nel modo più regolare."""
    sample = text[:64_000]
    best, best_score = ",", (0.0, 0)
    for mark in DELIMITERS.values():
        widths = []
        try:
            for row in islice(csv.reader(io.StringIO(sample, newline=""), delimiter=mark), 50):
                if row:
                    widths.append(len(row))
        except csv.Error:
            continue
        if len(widths) > 2 and len(sample) < len(text):
            widths.pop()  # l'ultima riga del campione può essere tagliata
        if not widths:
            continue
        common = max(set(widths), key=lambda width: (widths.count(width), width))
        if common > 1 and (score := (widths.count(common) / len(widths), common)) > best_score:
            best, best_score = mark, score
    return best


@contextmanager
def source_rows(data, source, delimiter, encoding, sheet):
    if source == "csv":
        contents = _decode(data, encoding)
        mark = detect_delimiter(contents) if delimiter == "auto" else DELIMITERS[delimiter]
        yield csv.reader(io.StringIO(contents, newline=""), delimiter=mark, strict=True), None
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


def _plain(value, decimal_comma=False):
    """Testo di una cella come lo scriverebbe una persona: date senza ora, numeri puliti."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == time() else value.isoformat(" ", "seconds")
    if isinstance(value, float):
        text = str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)
        return text.replace(".", ",") if decimal_comma else text
    return str(value)


def _csv_value(value, decimal_comma=False):
    if isinstance(value, str) and (
        value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@"))
    ):
        return "'" + value
    return _plain(value, decimal_comma)


def _csv_format(delimiter, lang):
    """(separatore, decimali con la virgola). In automatico segue l'Excel del Paese."""
    comma_country = lang in ("it", "fr", "de", "es", "pt")
    if delimiter == "auto":
        return (";", True) if comma_country else (",", False)
    return DELIMITERS[delimiter], delimiter == "semicolon" and comma_country


_DOT_NUMBER = re.compile(r"-?(?:0|[1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+)(?:\.\d+)?")
_COMMA_NUMBER = re.compile(r"-?(?:0|[1-9]\d*|[1-9]\d{0,2}(?:\.\d{3})+)(?:,\d+)?")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_SLASH_DATE = re.compile(r"\d{1,2}/\d{1,2}/\d{4}")


def _number(text):
    return float(text) if "." in text else int(text)


def _all_dates(values, pattern, layout):
    if not all(pattern.fullmatch(value) for value in values):
        return None
    try:
        return {value: datetime.strptime(value, layout).date() for value in values}
    except ValueError:
        return None


def _column_reader(values):
    """Come leggere una colonna, o None se deve restare testo.

    Vale solo se tutti i valori concordano: codici con zeri iniziali, numeri oltre
    15 cifre e forme ambigue (1.234, 03/04/2026) restano come sono scritti.
    """
    if not values or any(sum(c.isdigit() for c in value) > 15 for value in values):
        return None
    dot = all(_DOT_NUMBER.fullmatch(value) for value in values)
    comma = all(_COMMA_NUMBER.fullmatch(value) for value in values)
    if dot and comma:
        return None if any(c in value for value in values for c in ".,") else int
    if dot:
        return lambda text: _number(text.replace(",", ""))
    if comma:
        return lambda text: _number(text.replace(".", "").replace(",", "."))
    if known := _all_dates(values, _ISO_DATE, "%Y-%m-%d"):
        return known.__getitem__
    day_first = _all_dates(values, _SLASH_DATE, "%d/%m/%Y")
    month_first = _all_dates(values, _SLASH_DATE, "%m/%d/%Y")
    if bool(day_first) != bool(month_first):
        return (day_first or month_first).__getitem__
    return None


def _typed(rows):
    """Converte le colonne di numeri e date; la prima riga è l'intestazione."""
    if len(rows) < 2:
        return rows
    width = max(map(len, rows))
    readers = []
    for column in range(width):
        values = {row[column].strip() for row in rows[1:]
                  if column < len(row) and row[column] and row[column].strip()}
        readers.append(_column_reader(values))
    return [rows[0]] + [
        [readers[i](value.strip()) if readers[i] and value and value.strip() else value
         for i, value in enumerate(row)]
        for row in rows[1:]
    ]


def _preview_rows(rows, label=None, *, csv_export=False):
    sample = list(islice(_bounded_rows(rows), PREVIEW_ROWS + 1))
    raw = [row[:PREVIEW_COLUMNS] for row in sample[:PREVIEW_ROWS]]
    display = [[_plain(value) for value in row] for row in raw]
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
                if exported != display[i][j]:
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


def _page_tables(page):
    if _ruled_grid_cells(page) > MAX_PDF_GRID_CELLS:
        raise TabularError("table.limit")
    # A ruled digital table has real text and vector borders. Scanned pages
    # and layouts without detected rows are reported without a blank export.
    for table in page.find_tables(strategy="lines_strict").tables:
        values = [[value or "" for value in row] for row in _bounded_rows(table.extract())]
        if any(value.strip() for row in values for value in row):
            yield values


def _pdf_tables(data, pages, *, first_only=False):
    """[(pagina, righe)] delle tabelle nelle pagine scritte come "1-3, 7" (vuoto: tutte)."""
    with open_pdf(data) as pdf:
        try:
            wanted = list(dict.fromkeys(parse_pages(str(pages or ""), len(pdf))))
        except UserError as error:
            if error.key == "err.page_range":
                raise TabularError("table.page_missing") from error
            raise
        if len(wanted) > MAX_PDF_PAGES:
            raise UserError("err.pdf_too_many_pages", f"Massimo {MAX_PDF_PAGES} pagine", n=len(wanted), max=MAX_PDF_PAGES)
        tables = []
        cells = 0
        for number in wanted:
            for values in _page_tables(pdf[number - 1]):
                cells += sum(map(len, values))
                if len(tables) >= MAX_PDF_TABLES or cells > MAX_CELLS:
                    raise TabularError("table.limit")
                tables.append((number, values))
            if first_only and tables:
                break
        if not tables:
            raise TabularError("table.no_pdf_tables")
        return tables


def preview(data, source, delimiter, encoding, sheet, page):
    if source == "pdf":
        tables = _pdf_tables(data, page, first_only=True)
        return {**_preview_rows(tables[0][1]), "table_count": len(tables)}
    with source_rows(data, source, delimiter, encoding, sheet) as (rows, label):
        return _preview_rows(rows, label, csv_export=source == "xlsx")


_EMPTY_FORMULA = re.compile(rb"<c [^>]*>\s*<f[^>]*?(?:/>|>[^<]*</f>)\s*(?:<v\s*/>|<v>\s*</v>)?\s*</c>")


def formulas_without_value(data, sheet):
    """Formule mai calcolate da Excel: nel CSV la loro cella resta vuota."""
    book = load_workbook(io.BytesIO(data), read_only=True, keep_links=False)
    try:
        path = book.worksheets[sheet - 1]._worksheet_path.lstrip("/")
    finally:
        book.close()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return len(_EMPTY_FORMULA.findall(archive.read(path)))


def _write_xlsx(sheets):
    book = Workbook(write_only=True)
    output = io.BytesIO()
    try:
        for name, rows in sheets:
            worksheet = book.create_sheet(name)
            widths = {}
            for row in rows[:200]:
                for i, value in enumerate(row, 1):
                    longest = max(map(len, _plain(value).splitlines() or [""]))
                    widths[i] = max(widths.get(i, 8), min(60, longest + 2))
            for i, width in widths.items():
                worksheet.column_dimensions[get_column_letter(i)].width = width
            for row in rows:
                cells = []
                for value in row:
                    cell = WriteOnlyCell(worksheet, value=value)
                    if isinstance(value, str) or value is None:
                        cell.data_type = "s"
                    elif isinstance(value, date):
                        cell.number_format = "yyyy-mm-dd"
                    cells.append(cell)
                worksheet.append(cells)
        book.save(output)
    finally:
        book.close()
    return output.getvalue()


def convert(data, source, delimiter, encoding, sheet, page, *, numbers=False, lang="en"):
    """(bytes, estensione). Con `numbers` le colonne di numeri e date diventano tali in XLSX."""
    typed = _typed if numbers else (lambda rows: rows)
    if source == "pdf":
        tables = _pdf_tables(data, page)
        several = len({number for number, _ in tables}) > 1
        sheets = [(f"P{number} Table {i}" if several else f"Table {i}", typed(table))
                  for i, (number, table) in enumerate(tables, 1)]
        return _write_xlsx(sheets), "xlsx"
    with source_rows(data, source, delimiter, encoding, sheet) as (rows, _):
        if source == "xlsx":
            text = io.StringIO(newline="")
            mark, decimal_comma = _csv_format(delimiter, lang)
            writer = csv.writer(text, delimiter=mark)
            for row in _bounded_rows(rows):
                writer.writerow(_csv_value(value, decimal_comma) for value in row)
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
        return _write_xlsx([("CSV", typed(values))]), "xlsx"
