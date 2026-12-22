"""Smoke E2E su browser reale: l'app vera, servita da uvicorn, percorsa dall'UI.

Non fa parte della run normale: viene raccolto solo con ``VERSOCON_E2E=1`` e
Playwright installato (``pip install -r requirements-e2e.txt`` +
``python -m playwright install chromium``). La CI lo esegue nel job ``smoke-e2e``.

Copre il flusso principale: benvenuto al primo avvio (lingua live, opt-in
update spento di default, zero chiamate di rete), conversione foto con download
reale del file, editor PDF con anteprima pdf.js e anteprima live. Tutto in una
OUT_DIR temporanea di sessione: nessun dato utente viene toccato.
"""
from __future__ import annotations

import io
import os
import socket
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("VERSOCON_E2E") != "1",
    reason="smoke E2E: serve VERSOCON_E2E=1 e Playwright installato",
)

playwright_sync = pytest.importorskip("playwright.sync_api")

EXPECT_TIMEOUT = 20_000
WELCOME_TITLE = {"it": "Benvenuto in VersoCon", "en": "Welcome to VersoCon"}


@contextmanager
def _serve_app(app, *, lifespan="auto"):
    import uvicorn

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan=lifespan))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started:
        assert time.monotonic() < deadline, "server E2E non pronto in 30s"
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture(scope="session")
def base_url() -> str:
    from app.main import app

    with _serve_app(app) as url:
        yield url


@pytest.fixture(scope="session")
def browser():
    with playwright_sync.sync_playwright() as pw:
        chromium = pw.chromium.launch()
        yield chromium
        chromium.close()


class SmokePage:
    """Facciata minima: pagina, richieste osservate e igiene della console."""

    def __init__(self, page):
        self.page = page
        self.requests: list[str] = []
        self.errors: list[str] = []
        self.expected_http_errors: set[tuple[str, int]] = set()
        page.on("request", lambda r: self.requests.append(r.url))
        page.on("console", self._on_console)
        page.on("pageerror", lambda exc: self.errors.append(f"pageerror: {exc}"))

    def _on_console(self, msg):
        if any(
            msg.location.get("url") == url and f"status of {status}" in msg.text
            for url, status in self.expected_http_errors
        ):
            return
        if msg.type == "error" and "favicon" not in msg.text.lower():
            self.errors.append(msg.text)

    def goto(self, base_url: str) -> None:
        self.page.goto(base_url + "/", wait_until="load")

    def close_welcome(self) -> None:
        dlg = self.page.locator("#welcomeDlg")
        # A fresh context opens the dialog after local preferences finish loading.
        dlg.wait_for(state="visible", timeout=EXPECT_TIMEOUT)
        self.page.click("#welcomeOk")
        dlg.wait_for(state="hidden")

    def update_calls(self) -> list[str]:
        return [u for u in self.requests if "/api/update" in u]


HOME_ROW = {
    "pdf-print": "pdf-edit", "pdf": "image", "pdf-images": "photos", "rename": "photos",
    "office-pdf": "images-pdf", "cad-pdf": "images-pdf", "pdf-split": "pdf-merge", "pdf-compare": "pdf-merge",
    "image-ocr": "pdf-text", "scan": "pdf-text",
}


def open_tool(page, tool: str) -> None:
    """From home: the line of the job, then the tool in the bar at the top."""
    page.click("#studioHomeButton")
    page.click(f'[data-studio-tool="{HOME_ROW.get(tool, tool)}"]')
    if tool in HOME_ROW:
        page.click(f'#deskModes [data-tool="{tool}"]')


def choose_action(page, action: str) -> None:
    mode = {"signature": "sign", "cleanup": "redact", "rotate": "pages", "watermark": "edit"}[action]
    page.click(f'#deskModes [data-mode="{mode}"]')
    page.locator(f'#edTools [data-tool="{action}"]').press("Enter")


@pytest.fixture()
def smoke(browser):
    context = browser.new_context(accept_downloads=True)
    page = context.new_page()
    smoke = SmokePage(page)
    yield smoke
    context.close()
    assert smoke.errors == [], f"errori console/browser: {smoke.errors}"


def test_office_batch_previews_the_downloaded_pdf(smoke, base_url, office_docx, monkeypatch, tmp_path):
    import pymupdf
    from converters import office

    if office.engine_path() is None:
        # CI exercises the browser, API and actual PDF viewer without installing LibreOffice.
        with pymupdf.open() as pdf:
            for label in ("first", "second"):
                pdf.new_page().insert_text((54, 72), f"Office {label} page")
            output = pdf.tobytes()
        monkeypatch.setattr(office, "engine_path", lambda: office_docx)
        monkeypatch.setattr(office, "_run", lambda _, work: (work / "document.pdf").write_bytes(output))

    bad = tmp_path / "Errato.docx"
    bad.write_text("not an Office document", encoding="utf-8")
    page = smoke.page
    smoke.goto(base_url)
    smoke.close_welcome()
    open_tool(page, "office-pdf")
    smoke.expected_http_errors.add((base_url + "/api/office-to-pdf", 400))
    page.set_input_files("#officeInput", [office_docx, bad])
    page.locator("#officeConvert").press("Enter")
    expect = playwright_sync.expect
    expect(page.locator("#officePaper")).to_be_visible(timeout=EXPECT_TIMEOUT)
    expect(page.locator("#suboffice-pdf [data-batch-results] > li")).to_have_count(2)
    expect(page.locator("#suboffice-pdf [data-batch-results] > li").nth(1)).to_contain_text(bad.name)
    page.locator("#officeNextPage").press("Enter")
    expect(page.locator("#officeNextPage")).to_have_attribute("aria-disabled", "true")
    page.locator("#officePageText summary").press("Enter")
    expect(page.locator("#officePageText p")).to_contain_text("Office second page")
    download = page.locator("#suboffice-pdf [data-batch-results] a[download]")
    with page.expect_download() as save:
        download.click()
    with pymupdf.open(save.value.path()) as downloaded:
        assert downloaded[0].get_text().strip() == "Office first page"
        assert downloaded[1].get_text().strip() == "Office second page"
    page.locator(".office-result-preview").press("Enter")
    expect(page.locator("#officePreviewName")).to_be_focused()
    expect(page.locator("#officePaper")).to_be_visible(timeout=EXPECT_TIMEOUT)
    page.locator("#officeFit").press("Space")
    expect(page.locator("#officeFit")).to_have_attribute("aria-pressed", "true")
    assert page.locator("#suboffice-pdf .stage").evaluate("(stage) => stage.scrollHeight > stage.clientHeight")
    page.locator("#officeFit").press("Space")
    page.click("#officePrint")
    expect(page.locator("#pdfPrintLast")).to_have_value("2")
    page.click("#pdfPrintCancel")
    if evidence := os.environ.get("VERSOCON_OFFICE_EVIDENCE"):
        page.screenshot(path=str(Path(evidence) / "office-desktop.png"), full_page=True)
    page.emulate_media(reduced_motion="reduce")
    page.set_viewport_size({"width": 320, "height": 780})
    page.click("#themeToggle")
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    if evidence:
        page.screenshot(path=str(Path(evidence) / "office-mobile.png"), full_page=True)


def test_cad_checks_batch_and_previews_the_same_vector_pdf(smoke, base_url, monkeypatch, tmp_path):
    import ezdxf
    import pymupdf
    from converters import cad, cad_render

    sample = os.environ.get("VERSOCON_CAD_TEST_DWG")
    if sample and cad.engine_path() is not None:
        dwg = Path(sample)
        expected_blocker = "romans.shx"
    else:
        dwg = tmp_path / "Plàn côtes.dwg"
        dwg.write_bytes(b"AC1015" + b"x" * 100)
        doc = ezdxf.new("R2000", units=4)
        doc.modelspace().add_line((0, 0), (100, 50))
        doc.styles.new("CAD", dxfattribs={"font": "missing.shx"})
        doc.layout("Layout1").add_text("A", dxfattribs={"style": "CAD"})
        monkeypatch.setattr(cad, "engine_path", lambda: dwg)
        monkeypatch.setattr(cad, "_run_worker", lambda _, __, paper: cad_render._sheets(doc, paper))
        expected_blocker = "missing.shx"
    bad = tmp_path / "Corrotto.dwg"
    bad.write_bytes(b"not dwg")
    smoke.expected_http_errors.add((base_url + "/api/cad-inspect", 400))
    page = smoke.page
    smoke.goto(base_url)
    smoke.close_welcome()
    open_tool(page, "cad-pdf")
    root = page.locator("#subcad-pdf")
    page.set_input_files("#cadInput", [dwg, bad])
    page.select_option("#cadPaperSize", "A3")
    page.locator("#cadInspect").press("Enter")
    expect = playwright_sync.expect
    rows = root.locator("[data-batch-results] > li")
    expect(rows).to_have_count(3, timeout=EXPECT_TIMEOUT)
    expect(rows.filter(has_text=expected_blocker)).to_be_visible()
    expect(rows.filter(has_text=expected_blocker).locator("a")).to_have_count(0)
    expect(rows.filter(has_text=bad.name)).to_be_visible()
    expect(rows.filter(has_text="A3")).to_contain_text("420 × 297 mm")
    expect(page.locator("#cadPaper")).to_be_visible(timeout=EXPECT_TIMEOUT)
    download = root.locator("a[download]")
    address = download.get_attribute("href")
    assert any(url.endswith(address) for url in smoke.requests)
    with page.expect_download() as save:
        download.click()
    copied = Path(save.value.path()).read_bytes()
    assert copied == page.request.get(base_url + address).body()
    with pymupdf.open(stream=copied, filetype="pdf") as output:
        assert not output[0].get_images()
        assert len(output[0].get_drawings()) >= 2
        assert output[0].rect.width * 25.4 / 72 == pytest.approx(420, abs=.01)
    root.locator("[data-batch-preview]").press("Enter")
    expect(page.locator("#cadPreviewName")).to_be_focused()
    expect(page.locator("#cadPaper")).to_be_visible()
    page.click("#cadPrint")
    expect(page.locator("#pdfPrintLast")).to_have_value("1")
    page.click("#pdfPrintCancel")
    if evidence := os.environ.get("VERSOCON_CAD_EVIDENCE"):
        page.screenshot(path=str(Path(evidence) / "cad-desktop.png"), full_page=True)
    if axe := os.environ.get("VERSOCON_AXE"):
        page.add_script_tag(path=axe)
        assert page.evaluate("""async () => (await axe.run("#subcad-pdf")).violations
          .filter(v => ["serious","critical"].includes(v.impact)).map(v => v.id)""") == []
    page.set_viewport_size({"width": 390, "height": 844})
    page.emulate_media(reduced_motion="reduce")
    page.click("#themeToggle")
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    if axe:
        assert page.evaluate("""async () => (await axe.run("#subcad-pdf")).violations
          .filter(v => ["serious","critical"].includes(v.impact)).map(v => v.id)""") == []
    if evidence:
        page.screenshot(path=str(Path(evidence) / "cad-mobile.png"), full_page=True)


def test_cad_font_selection_unlocks_the_same_batch(smoke, base_url, monkeypatch, tmp_path, cad_font_files):
    import ezdxf
    from converters import cad, cad_render
    from converters.cad_fonts import ExplicitFonts

    doc = ezdxf.new("R2000", units=4)
    for path in cad_font_files:
        doc.styles.new(path.suffix[1:], dxfattribs={"font": path.name})
        doc.modelspace().add_text("A x", dxfattribs={"style": path.suffix[1:], "height": 15})
    docs = [tmp_path / f"{stem}.dwg" for stem in ("First", "Second")]
    for target in docs:
        target.write_bytes(b"AC1015" + b"x" * 100)
    monkeypatch.setattr(cad, "engine_path", lambda: docs[0])
    monkeypatch.setattr(cad, "_run_worker",
                        lambda _, work, paper: cad_render._sheets(doc, paper, ExplicitFonts(work / "fonts")))
    page = smoke.page
    smoke.goto(base_url)
    smoke.close_welcome()
    open_tool(page, "cad-pdf")
    root = page.locator("#subcad-pdf")
    page.set_input_files("#cadInput", docs)
    page.locator("#cadInspect").press("Enter")
    expect = playwright_sync.expect
    expect(root.locator("[data-batch-results] .cad-issues")).to_have_count(2)
    root.locator(".cad-fonts summary").press("Space")
    page.set_input_files("#cadFontInput", list(cad_font_files))
    for path in cad_font_files:
        expect(page.locator("#cadFontsStatus")).to_contain_text(path.name)
    expect(root.locator("[data-batch-results] > li")).to_have_count(0)
    page.locator("#cadInspect").press("Enter")
    expect(root.locator("[data-batch-results] a[download]")).to_have_count(2)
    expect(page.locator("#cadPaper")).to_be_visible(timeout=EXPECT_TIMEOUT)
    if evidence := os.environ.get("VERSOCON_CAD_FONTS_EVIDENCE"):
        page.screenshot(path=str(Path(evidence) / "fonts-desktop.png"), full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    page.emulate_media(reduced_motion="reduce")
    page.click("#themeToggle")
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    if axe := os.environ.get("VERSOCON_AXE"):
        page.add_script_tag(path=axe)
        issues = page.evaluate("""async () => (await axe.run("#subcad-pdf")).violations
          .filter(v => ["serious","critical"].includes(v.impact))
          .map(v => ({id: v.id, nodes: v.nodes.map(n => [n.target, n.failureSummary])}))""")
        assert not issues, issues
    if evidence:
        page.screenshot(path=str(Path(evidence) / "fonts-mobile.png"), full_page=True)
    page.locator("#cadFontsClear").press("Enter")
    expect(root.locator('[data-file-picker="cadFontInput"]')).to_be_focused()
    expect(root.locator("[data-batch-results] a[download]")).to_have_count(0)


def test_cad_batch_stops_after_visible_current_file(smoke, base_url, monkeypatch, tmp_path):
    import ezdxf
    from converters import cad, cad_render

    doc = ezdxf.new("R2000", units=4)
    doc.modelspace().add_line((0, 0), (100, 50))
    sample = b"AC1015" + b"x" * 100
    first, second = [tmp_path / f"{stem}.dwg" for stem in ("First", "Second")]
    first.write_bytes(sample)
    second.write_bytes(sample)
    started = threading.Event()
    release = threading.Event()
    handled = []

    def held_worker(_, work, paper):
        handled.append((work / "drawing.dwg").read_bytes())
        started.set()
        assert release.wait(5)
        return cad_render._sheets(doc, paper)

    monkeypatch.setattr(cad, "engine_path", lambda: first)
    monkeypatch.setattr(cad, "_run_worker", held_worker)
    page = smoke.page
    smoke.goto(base_url)
    smoke.close_welcome()
    open_tool(page, "cad-pdf")
    root = page.locator("#subcad-pdf")
    page.set_input_files("#cadInput", [first, second])
    page.locator("#cadInspect").press("Enter")
    try:
        assert started.wait(5)
        cancel = root.locator("[data-batch-cancel]")
        playwright_sync.expect(cancel).to_be_focused()
        cancel.press("Enter")
    finally:
        release.set()
    playwright_sync.expect(page.locator("#cadInspect")).to_be_focused()
    playwright_sync.expect(root.locator("[data-batch-results] > li")).to_have_count(1)
    playwright_sync.expect(root.locator("[data-batch-status]")).to_contain_text("1")
    assert handled == [sample]


def test_pdf_reading_mode_previews_mixed_book_and_downloads_text(smoke, base_url, tmp_path):
    import pymupdf

    with pymupdf.open() as book, pymupdf.open() as scan_source:
        page = book.new_page()
        page.insert_text((55, 60), "Chapter one", fontsize=24)
        page.insert_text((55, 140), "The first line starts here.\nThe paragraph continues here.", fontsize=14)
        scan = scan_source.new_page()
        scan.insert_text((55, 60), "Chapter two", fontsize=24)
        scan.insert_text((55, 145), "A bridge crosses the river.\nThe path leads back to town.", fontsize=14)
        for size in (20, 34, 48, 62):
            scan.draw_circle((225, 325), size, color=(0.2, 0.4, 0.7), width=2)
        book.new_page().insert_image(scan.rect, pixmap=scan.get_pixmap(dpi=200))
        pdf = tmp_path / "Book – sample.pdf"
        book.save(pdf, deflate=True)

    page = smoke.page
    smoke.goto(base_url)
    smoke.close_welcome()
    if not page.request.get(base_url + "/api/config").json()["ocr"]["available"]:
        pytest.skip("Tesseract is required for the scanned book page")
    open_tool(page, "pdf-text")
    page.set_input_files("#txtPdfIn", pdf)
    page.select_option("#txtLang", "eng")
    page.select_option("#txtLayout", "reading")
    page.locator("#btnTxtExtract").press("Enter")
    preview = page.locator("#txtPreview")
    playwright_sync.expect(preview).to_contain_text("The path leads back to town.", timeout=EXPECT_TIMEOUT)
    result = preview.text_content()
    assert "Chapter one\n\nThe first line starts here. The paragraph continues here." in result
    assert "A bridge crosses the river. The path leads back to town." in result
    with page.expect_download() as downloaded:
        page.click("#txtDownload")
    assert downloaded.value.path().read_text(encoding="utf-8") == result


def test_tabular_preview_batch_and_zip(smoke, base_url):
    from openpyxl import load_workbook

    page = smoke.page
    expect = playwright_sync.expect
    smoke.goto(base_url)
    smoke.close_welcome()
    open_tool(page, "tables")
    page.set_input_files("#tableInput", [
        {"name": "clienti – Roma.csv", "mimeType": "text/csv", "buffer": b'id;name\n00123;Ada'},
        {"name": "ordini.csv", "mimeType": "text/csv", "buffer": b'id;total\n00009;10'},
    ])
    page.select_option("#tableDelimiter", "semicolon")
    expect(page.locator("#tablePreview td").get_by_text("00123")).to_be_visible(timeout=EXPECT_TIMEOUT)
    page.click("#tableConvert")
    results = page.locator("#tabTables [data-batch-results] a[download]")
    expect(results).to_have_count(2, timeout=EXPECT_TIMEOUT)
    with page.expect_download() as downloaded:
        page.click("#tabTables [data-batch-zip]")
    with zipfile.ZipFile(downloaded.value.path()) as archive:
        assert sorted(archive.namelist()) == ["clienti – Roma.xlsx", "ordini.xlsx"]
        for name, identifier in [("clienti – Roma.xlsx", "00123"), ("ordini.xlsx", "00009")]:
            book = load_workbook(io.BytesIO(archive.read(name)))
            try:
                assert book.active["A2"].value == identifier
            finally:
                book.close()
    assert not smoke.update_calls()


def test_tabular_preview_selection_and_visible_changes(smoke, base_url):
    from openpyxl import Workbook

    book = Workbook()
    book.active.title = "Sales"
    book.active.append(["Identifier"])
    cell = book.active.cell(2, 1, "=literal")
    cell.data_type = "s"
    source = io.BytesIO()
    book.save(source)
    book.close()

    page = smoke.page
    expect = playwright_sync.expect
    page.set_viewport_size({"width": 390, "height": 840})
    smoke.goto(base_url)
    smoke.close_welcome()
    open_tool(page, "tables")
    expect(page.locator("#tableOptions")).to_be_hidden()
    transfer = page.evaluate_handle("""() => {
      const data = new DataTransfer();
      data.items.add(new File(['id\\n00123'], 'first.csv', {type:'text/csv'}));
      return data;
    }""")
    page.dispatch_event("#tabTables", "dragenter", {"dataTransfer": transfer})
    page.dispatch_event("#tabTables", "dragover", {"dataTransfer": transfer})
    expect(page.locator("body")).to_have_class("dragging")
    page.dispatch_event("#tabTables", "drop", {"dataTransfer": transfer})
    expect(page.locator("body")).not_to_have_class("dragging")
    page.set_input_files("#tableInput", {
        "name": "sales.xlsx", "mimeType": "application/octet-stream", "buffer": source.getvalue(),
    })
    expect(page.locator("#tabTables [data-batch-files]")).to_contain_text("CSV → XLSX")
    expect(page.locator("#tabTables [data-batch-files]")).to_contain_text("XLSX → CSV")
    expect(page.locator("#tableEncoding")).to_be_visible()
    expect(page.locator("#tableSheet")).to_be_visible()
    expect(page.locator("#tablePage")).to_be_hidden()
    page.select_option("#tablePreviewFile", "1")
    expect(page.locator("#tablePreview caption")).to_contain_text("sales.xlsx · Sales", timeout=EXPECT_TIMEOUT)
    expect(page.locator("#tablePreview del")).to_have_text("=literal")
    expect(page.locator("#tablePreview ins")).to_have_text("'=literal")
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    page.select_option("#tablePreviewFile", "0")
    expect(page.locator("#tablePreview caption")).to_contain_text("first.csv", timeout=EXPECT_TIMEOUT)
    expect(page.locator("#tablePreview td").get_by_text("00123")).to_be_visible()
    page.select_option("#tablePreviewFile", "1")
    expect(page.locator("#tablePreview ins")).to_have_text("'=literal", timeout=EXPECT_TIMEOUT)

    page.click('#tabTables [data-batch-remove="0"]')
    expect(page.locator("#tableEncoding")).to_be_hidden()
    expect(page.locator("#tableSheet")).to_be_visible()
    page.click("#tableConvert")
    link = page.locator("#tabTables [data-batch-results] a[download]")
    expect(link).to_be_visible(timeout=EXPECT_TIMEOUT)
    with page.expect_download() as downloaded:
        link.click()
    assert Path(downloaded.value.path()).read_text(encoding="utf-8-sig").splitlines() == ["Identifier", "'=literal"]


def test_primo_avvio_benvenuto_lingua_e_optin_off(smoke, base_url):
    page = smoke.page
    smoke.goto(base_url)

    dlg = page.locator("#welcomeDlg")
    expect = playwright_sync.expect
    expect(dlg).to_be_visible(timeout=EXPECT_TIMEOUT)
    assert page.evaluate("document.activeElement && document.activeElement.id") == "welcomeTour"

    lang = page.evaluate("window.IC.lang")
    target = "en" if lang == "it" else "it"
    page.select_option("#welcomeLang", target)
    expect(page.locator("#welcomeTitle")).to_have_text(WELCOME_TITLE[target], timeout=EXPECT_TIMEOUT)

    page.click("#welcomeOk")
    expect(dlg).not_to_be_visible(timeout=EXPECT_TIMEOUT)
    # l'evento `close` del dialog è accodato: attende che lo stato sia salvato
    page.wait_for_function(
        "() => localStorage.getItem('versocon.onboarded') === '1'", timeout=EXPECT_TIMEOUT
    )
    assert page.evaluate("localStorage.getItem('versocon.updatecheck')") == "0"
    assert smoke.update_calls() == []

    page.reload(wait_until="load")
    expect(dlg).not_to_be_visible(timeout=EXPECT_TIMEOUT)
    assert smoke.update_calls() == []


def test_preferenze_desktop_conservate_su_una_nuova_porta(smoke, browser, base_url, monkeypatch, tmp_path):
    from app.main import app
    from app import update

    checks = []
    monkeypatch.setattr(app.state, "preferences_path", tmp_path / "prefs.sqlite3", raising=False)
    monkeypatch.setattr(update, "_fetch_latest", lambda _: checks.append(True) or {"tag_name": "v0.0.1"})
    first = smoke.page
    expect = playwright_sync.expect
    smoke.goto(base_url)
    first.select_option("#welcomeLang", "de")
    expect(first.locator("html")).to_have_attribute("lang", "de")
    first.select_option("#welcomeTheme", "manga")
    first.check("#welcomeUpdate")
    with first.expect_response(lambda response: response.url.endswith("/api/preferences")
                               and '"onboarded"' in (response.request.post_data or "")) as saved:
        smoke.close_welcome()
    assert saved.value.status == 204
    assert checks == []

    with _serve_app(app, lifespan="off") as next_url, browser.new_context() as context:
        assert next_url != base_url
        second = context.new_page()
        with second.expect_response("**/api/update-check") as checked:
            second.goto(next_url)
        assert checked.value.ok
        expect(second.locator("html")).to_have_attribute("lang", "de")
        expect(second.locator("html")).to_have_attribute("data-theme", "manga")
        expect(second.locator("#welcomeDlg")).to_be_hidden()
        second.click("#btnAboutHead")
        expect(second.locator("#welcomeUpdate")).to_be_checked()
        with second.expect_response(lambda response: response.url.endswith("/api/preferences")
                                    and '"update_check":false' in (response.request.post_data or "")) as disabled:
            second.uncheck("#welcomeUpdate")
        assert disabled.value.status == 204

    with browser.new_context() as context:
        third = context.new_page()
        third.goto(base_url)
        expect(third.locator("html")).to_have_attribute("lang", "de")
        third.click("#btnAboutHead")
        expect(third.locator("#welcomeUpdate")).not_to_be_checked()
    assert checks == [True]


def test_aggiornamento_store_dal_pulsante_con_consenso_separato(smoke, base_url, monkeypatch):
    from app import store_updates, update

    events = []
    monkeypatch.setattr(update, "is_store_edition", lambda: True)
    monkeypatch.setattr(update, "_fetch_latest", lambda _: pytest.fail("Store contacted GitHub"))
    monkeypatch.setattr(store_updates, "has_update", lambda: events.append("check") or True)
    monkeypatch.setattr(store_updates, "install_update", lambda: events.append("install") or "cancelled")
    page = smoke.page
    expect = playwright_sync.expect
    smoke.goto(base_url)
    page.select_option("#welcomeLang", "en")
    expect(page.locator("#welcomeUpdateHint")).to_contain_text("Microsoft Store", timeout=EXPECT_TIMEOUT)
    assert events == []
    expect(page.locator("#welcomeOpenBtn")).to_be_hidden()

    page.locator("#welcomeCheckBtn").press("Enter")
    expect(page.locator("#welcomeOpenBtn")).to_have_text("Install update", timeout=EXPECT_TIMEOUT)
    expect(page.locator("#welcomeUpdateState")).to_contain_text("Save your work")
    assert events == ["check"]
    assert page.evaluate("localStorage.getItem('versocon.updatecheck')") in (None, "0")

    page.click("#welcomeOpenBtn")
    expect(page.locator("#welcomeUpdateState")).to_have_text("Installation cancelled.", timeout=EXPECT_TIMEOUT)
    assert events == ["check", "install"]


def test_aggiornamento_store_offre_scheda_ufficiale_se_indisponibile(smoke, base_url, monkeypatch):
    from app import store_updates, update

    def unavailable():
        raise store_updates.StoreUpdateError("test: service unavailable")

    opened = []
    monkeypatch.setattr(update, "is_store_edition", lambda: True)
    monkeypatch.setattr(store_updates, "has_update", unavailable)
    monkeypatch.setattr(update.os, "startfile", opened.append, raising=False)
    page = smoke.page
    expect = playwright_sync.expect
    smoke.goto(base_url)
    page.select_option("#welcomeLang", "en")
    page.click("#welcomeCheckBtn")
    expect(page.locator("#welcomeUpdateState")).to_contain_text("could not be checked", timeout=EXPECT_TIMEOUT)
    expect(page.locator("#welcomeOpenBtn")).to_have_text("Open Microsoft Store", timeout=EXPECT_TIMEOUT)
    assert opened == []
    with page.expect_response("**/api/update-open") as response:
        page.click("#welcomeOpenBtn")
    assert response.value.json()["url"] == update.STORE_URI
    assert opened == [update.STORE_URI]


def test_find_a_function_with_the_keyboard(smoke, base_url):
    page = smoke.page
    expect = playwright_sync.expect
    smoke.goto(base_url)
    smoke.close_welcome()
    page.evaluate("() => window.IC.setLang('en')")
    page.keyboard.press("Control+k")
    expect(page.locator("#palInput")).to_be_focused()
    page.keyboard.type("heic")
    expect(page.locator("#palList [role=option]").first).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#pal")).to_be_hidden()
    page.keyboard.press("Control+k")
    page.keyboard.type("zzzz")
    expect(page.locator("#palNone")).to_be_visible()
    page.fill("#palInput", "watermark")
    page.keyboard.press("Enter")
    expect(page.locator("#subpdf-edit")).to_be_visible()


def test_guided_tour_visits_every_job_and_leaves_nothing_behind(smoke, base_url):
    from app.main import unsaved_results

    page = smoke.page
    page.set_viewport_size({"width": 1366, "height": 800})
    expect = playwright_sync.expect
    before = unsaved_results()
    smoke.goto(base_url)
    page.locator("#welcomeTour").wait_for(state="visible", timeout=EXPECT_TIMEOUT)
    page.keyboard.press("Enter")   # the button has the focus
    card = page.locator(".tour-card")
    title = page.locator("#tourTitle")
    expect(card).to_be_visible(timeout=EXPECT_TIMEOUT)
    total = page.locator(".tour-count progress").evaluate("bar => bar.max")
    seen = []
    for step in range(int(total)):
        page.wait_for_function("n => document.querySelector('.tour-count progress').value === n", arg=step + 1)
        page.wait_for_function("() => document.querySelector('.tour-ring').getBoundingClientRect().width > 0")
        seen.append(title.text_content())
        if title.text_content() == page.evaluate("IC.t('tour.select.t')"):
            line = page.locator("#edText span").filter(has_text="Studio Aurora").first
            line.wait_for(timeout=EXPECT_TIMEOUT)
            page.wait_for_timeout(700)
            box = line.bounding_box()
            page.mouse.move(box["x"] + 2, box["y"] + box["height"] / 2)
            page.mouse.down()
            page.mouse.move(box["x"] + box["width"] * .8, box["y"] + box["height"] / 2, steps=6)
            page.mouse.up()
            page.click('#edBubble [data-bubble="highlight"]')
            expect(page.locator(".tour-done")).to_have_text(page.evaluate("IC.t('tour.done')"), timeout=EXPECT_TIMEOUT)
        page.click(".tour-next")
    expect(card).to_be_hidden()
    assert len(set(seen)) == total
    expect(page.locator("#studioHome")).to_be_visible()
    page.wait_for_function("() => Object.keys(window.VDesk).length && !['pdf-edit','image','photos','images-pdf',"
                           "'pdf-split','pdf-text','tables'].some(key => window.VDesk.count(key))")
    assert unsaved_results() == before, "closing the app must not warn about practice files"
    open_tool(page, "tables")
    page.click("#btnHelp")
    expect(title).to_have_text(page.evaluate("IC.t('tour.file.t')"))
    page.keyboard.press("Escape")
    expect(card).to_be_hidden()


@pytest.mark.parametrize("theme", ["pro", "light", "manga"])
def test_layout_stretto_e_contrasto_controlli_batch(smoke, base_url, theme):
    page = smoke.page
    expect = playwright_sync.expect
    page.set_viewport_size({"width": 320, "height": 850})
    page.emulate_media(reduced_motion="reduce")
    smoke.goto(base_url)
    smoke.close_welcome()
    page.evaluate("theme => window.VTheme.set(theme)", theme)
    open_tool(page, "image")

    for language in ["it", "de", "fr", "ja"]:
        page.evaluate("language => window.IC.setLang(language)", language)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (theme, language)
        assert page.locator(".masthead-right").evaluate("""toolbar => {
          const centers = [...toolbar.children].filter(element => element.offsetParent).map(element => {
            const rect = element.getBoundingClientRect();
            return (rect.top + rect.bottom) / 2;
          });
          return Math.max(...centers) - Math.min(...centers) <= 4;
        }"""), (theme, language)

    contrast = page.evaluate("""() => {
      const luminance = color => color.match(/\\d+/g).slice(0, 3)
        .map(n => n / 255)
        .map(n => n <= 0.04045 ? n / 12.92 : ((n + 0.055) / 1.055) ** 2.4)
        .reduce((sum, n, i) => sum + n * [0.2126, 0.7152, 0.0722][i], 0);
      return Object.fromEntries(['#btnCImg', '#deskModes [aria-pressed="true"]', '#cimg .pick [aria-checked="true"]'].map(selector => {
        const style = getComputedStyle(document.querySelector(selector));
        const a = luminance(style.color), b = luminance(style.backgroundColor);
        return [selector, (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)];
      }));
    }""")
    assert min(contrast.values()) >= 4.5, (theme, contrast)
    expect(page.locator("#cImgTargetHint")).to_be_hidden()
    page.select_option("#cImgMode", "target")
    expect(page.locator("#cImgTargetHint")).to_be_visible()
    page.select_option("#cImgMode", "balanced")
    page.click("#cimg .more summary")
    expect(page.locator("#cImgQ")).to_be_visible()
    page.locator('#deskModes [data-tool="pdf"]').press("Enter")
    expect(page.locator('#deskModes [data-tool="pdf"]')).to_have_attribute("aria-pressed", "true")
    expect(page.locator('#deskModes [data-tool="image"]')).to_have_attribute("aria-pressed", "false")
    open_tool(page, "pdf-text")
    for language in ["it", "de", "fr", "ja"]:
        page.evaluate("language => window.IC.setLang(language)", language)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (theme, language)
    page.set_viewport_size({"width": 1280, "height": 900})
    assert page.locator(".masthead").evaluate("""header => {
      const [brand, modes, controls] = ['.brand', '.modes', '.masthead-right']
        .map(part => header.querySelector(part).getBoundingClientRect());
      return brand.right <= modes.left && modes.right <= controls.left && Math.abs(brand.top - controls.top) <= 4;
    }""")


@pytest.fixture()
def png_file(tmp_path: Path) -> Path:
    from PIL import Image

    path = tmp_path / "e2e-foto.png"
    Image.new("RGB", (64, 48), (200, 40, 40)).save(path)
    return path


@pytest.mark.parametrize("key", ["Enter", "Space"])
def test_scelta_foto_da_tastiera(smoke, base_url, png_file, key):
    page = smoke.page
    smoke.goto(base_url)
    smoke.close_welcome()
    page.locator('[data-studio-tool="photos"]').press("Enter")
    with page.expect_file_chooser(timeout=EXPECT_TIMEOUT) as event:
        page.locator("#photoPick").press(key)
    event.value.set_files(str(png_file))
    playwright_sync.expect(page.locator("#fileList .fname")).to_have_text(png_file.name)


@pytest.mark.parametrize("tool,input_id,multiple", [
    ("pdf-images", "pdfIn", False),
    ("images-pdf", "imgToPdfIn", True),
    ("pdf-text", "txtPdfIn", False),
    ("pdf-merge", "mergeIn", True),
    ("pdf-split", "splitIn", False),
    ("pdf-edit", "edPdfIn", False),
    ("pdf-edit", "edSigImg", False),
    ("scan", "scanIn", True),
    ("pdf", "cPdfIn", False),
    ("rename", "renameIn", True),
    ("video", "videoIn", False),
])
def test_selettori_file_raggiungibili_da_tastiera(smoke, base_url, tool, input_id, multiple):
    page = smoke.page
    expect = playwright_sync.expect
    smoke.goto(base_url)
    smoke.close_welcome()
    page.bring_to_front()
    open_tool(page, tool)
    if input_id == "edSigImg":
        page.set_input_files("#edPdfIn", {"name": "a.pdf", "mimeType": "application/pdf",
                                          "buffer": page.request.get(base_url + "/api/practice-pdf").body()})
        choose_action(page, "signature")

    button = page.locator(f'[data-file-picker="{input_id}"]')
    expect(button).to_be_visible(timeout=EXPECT_TIMEOUT)
    for _ in range(40):
        page.keyboard.press("Tab")
        if button.evaluate("element => element === document.activeElement"):
            break
    expect(button).to_be_focused()
    with page.expect_file_chooser(timeout=EXPECT_TIMEOUT) as event:
        button.press("Space" if multiple else "Enter")
    assert event.value.element.get_attribute("id") == input_id
    assert event.value.is_multiple() is multiple


def test_conversione_foto_con_download_reale(smoke, base_url, png_file):
    from PIL import Image

    page = smoke.page
    smoke.goto(base_url)
    smoke.close_welcome()

    page.set_input_files("#studioFiles", str(png_file))
    expect = playwright_sync.expect
    expect(page.locator("#studioFilterStatus")).to_be_visible()
    page.locator('[data-studio-tool="photos"]').click()
    expect(page.locator("#fileList li.file")).to_have_count(1, timeout=EXPECT_TIMEOUT)

    page.click('.seg-btn[data-fmt="jpeg"]')
    page.click("#btnConvert")
    link = page.locator("#resultsList a[download]")
    expect(link).to_be_visible(timeout=EXPECT_TIMEOUT)
    assert page.locator("#resultsList .fname").inner_text() == "e2e-foto.jpg"

    with page.expect_download(timeout=EXPECT_TIMEOUT) as dl:
        link.click()
    download = dl.value
    assert download.suggested_filename == "e2e-foto.jpg"
    data = Path(download.path()).read_bytes()
    assert data[:2] == b"\xff\xd8"
    img = Image.open(io.BytesIO(data))
    assert (img.format, img.size) == ("JPEG", (64, 48))
    page.click("#studioHomeButton")
    expect(page.locator("#studioHome")).to_be_visible()
    page.locator('[data-studio-tool="photos"]').click()
    expect(link).to_be_visible()


def test_studio_home_routes_every_tool_and_keeps_mixed_files(smoke, base_url):
    page = smoke.page
    expect = playwright_sync.expect
    smoke.goto(base_url)
    smoke.close_welcome()
    routes = {
        "office-pdf": "suboffice-pdf", "cad-pdf": "subcad-pdf", "pdf-edit": "subpdf-edit",
        "pdf-text": "subpdf-text", "pdf-merge": "subpdf-merge", "image": "cimg",
        "tables": "tabTables", "video": "tabVideo", "photos": "tabPhotos",
        "pdf-images": "subpdf-images", "images-pdf": "subimages-pdf", "pdf-compare": "subpdf-compare",
        "pdf-split": "subpdf-split", "scan": "subscan", "pdf": "cpdf", "rename": "crename",
        "pdf-print": "subpdf-print", "image-ocr": "ocrImageBatch",
    }
    expect(page.locator("[data-studio-tool]")).to_have_count(8)
    for tool, target in routes.items():
        open_tool(page, tool)
        expect(page.locator("#" + target)).to_be_visible()
        page.click("#studioHomeButton")
        expect(page.locator("#studioTitle")).to_be_focused()
    files = [
        {"name": "Relazione.xlsx", "mimeType": "application/octet-stream", "buffer": b"office"},
        {"name": "Pianta.dwg", "mimeType": "application/octet-stream", "buffer": b"cad"},
    ]
    page.set_input_files("#studioFiles", files)
    page.locator('[data-studio-tool="office-pdf"]').click()
    expect(page.locator("#suboffice-pdf [data-batch-files]")).to_contain_text("Relazione.xlsx")
    page.click("#studioHomeButton")
    page.locator('[data-studio-tool="cad-pdf"]').click()
    expect(page.locator("#subcad-pdf [data-batch-files]")).to_contain_text("Pianta.dwg")
    open_tool(page, "office-pdf")
    expect(page.locator("#suboffice-pdf [data-batch-files]")).to_contain_text("Relazione.xlsx")


def test_studio_print_renders_only_selected_pdf_pages_and_respects_permissions(smoke, base_url, tmp_path):
    import pymupdf

    source = tmp_path / "Documento 日本語.pdf"
    protected = tmp_path / "Sola lettura.pdf"
    with pymupdf.open() as pdf:
        for width, height, color in [(595, 842, (1, 0, 0)), (842, 595, (0, 0, 1))]:
            sheet = pdf.new_page(width=width, height=height)
            sheet.draw_rect(sheet.rect + (70, 70, -70, -70), color=color, fill=color)
        pdf.save(source)
        pdf.save(protected, encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="qa-print-owner",
                 user_pw="", permissions=0)

    page = smoke.page
    page.add_init_script("window.print = () => { window.printRequests = (window.printRequests || 0) + 1; }")
    smoke.goto(base_url)
    smoke.close_welcome()
    page.set_input_files("#studioFiles", str(source))
    page.locator('[data-studio-tool="pdf-print"]').click()
    expect = playwright_sync.expect
    expect(page.locator("#printPdfPaper")).to_be_visible(timeout=EXPECT_TIMEOUT)
    page.click("#printPdfPrint")
    page.fill("#pdfPrintFirst", "2")
    page.click("#pdfPrintConfirm")
    page.wait_for_function("() => window.printRequests === 1", timeout=EXPECT_TIMEOUT)
    printed = page.pdf(prefer_css_page_size=True)
    with pymupdf.open(stream=printed, filetype="pdf") as output:
        assert len(output) == 1
        assert abs(output[0].rect.width - 842) < 2 and abs(output[0].rect.height - 595) < 2
        assert output[0].get_pixmap().pixel(150, 150)[:3] == (0, 0, 255)
        assert output[0].get_text().strip() == ""
    page.evaluate("window.dispatchEvent(new Event('afterprint'))")
    expect(page.locator("#pdfPrintSheet canvas")).to_have_count(0)
    page.set_input_files("#printPdfInput", str(protected))
    expect(page.locator("#printPdfPreviewName")).to_have_text(protected.name)
    expect(page.locator("#printPdfPrint")).to_be_enabled(timeout=EXPECT_TIMEOUT)
    page.click("#printPdfPrint")
    page.click("#pdfPrintConfirm")
    expect(page.locator("#pdfPrintStatus")).to_have_text(
        page.evaluate("window.IC.t('print.restricted')"), timeout=EXPECT_TIMEOUT,
    )
    assert page.evaluate("window.printRequests") == 1
    page.click("#pdfPrintCancel")


def test_compressione_immagini_batch_con_errore_e_zip(smoke, base_url, png_file, tmp_path):
    from PIL import Image

    second = tmp_path / "caffè, #2.png"
    Image.new("RGB", (40, 24), "blue").save(second)
    empty = tmp_path / "vuoto.png"
    empty.touch()
    page = smoke.page
    expect = playwright_sync.expect
    smoke.goto(base_url)
    smoke.close_welcome()
    open_tool(page, "image")
    panel = page.locator("#cimg")
    expect(page.locator("#btnCImg")).to_be_disabled()
    with page.expect_file_chooser() as picker:
        panel.locator("[data-batch-pick]").press("Enter")
    picker.value.set_files([str(png_file), str(empty)])
    page.set_input_files("#cImgIn", str(second))
    expect(panel.locator("[data-batch-files] li")).to_have_count(3)
    page.click("#cimg .more summary")
    page.fill("#cImgMaxSide", "32")
    smoke.expected_http_errors.add((base_url + "/api/compress-image", 400))
    page.click("#btnCImg")
    expect(panel.locator("[data-batch-results] .ferr")).to_have_count(1, timeout=EXPECT_TIMEOUT)
    expect(panel.locator("[data-batch-results] a[download]")).to_have_count(2)
    expect(panel.locator("[data-batch-results] .fsaved")).to_have_count(0)
    first_download = panel.locator("[data-batch-results] a[download]").first
    first_download.focus()
    page.evaluate("() => window.IC.setLang('en')")
    expect(first_download).to_be_focused()

    with page.expect_download(timeout=EXPECT_TIMEOUT) as event:
        panel.locator("[data-batch-zip]").click()
    with zipfile.ZipFile(event.value.path()) as archive:
        assert archive.namelist() == ["e2e-foto_c.jpg", "caffè, #2_c.jpg"]
        for name, size in zip(archive.namelist(), [(32, 24), (32, 19)]):
            with Image.open(io.BytesIO(archive.read(name))) as image:
                assert (image.format, image.size) == ("JPEG", size)


def test_compressione_immagini_batch_annullabile(smoke, base_url, png_file, tmp_path):
    from PIL import Image

    second = tmp_path / "second.png"
    Image.new("RGB", (40, 24), "blue").save(second)
    page = smoke.page
    expect = playwright_sync.expect
    smoke.goto(base_url)
    smoke.close_welcome()
    open_tool(page, "image")
    panel = page.locator("#cimg")
    page.set_input_files("#cImgIn", [str(png_file), str(second)])

    def cancel_during_first_upload(route):
        expect(panel.locator("[data-batch-status]")).to_contain_text("1")
        panel.locator("[data-batch-cancel]").click()
        route.continue_()

    page.route("**/api/compress-image", cancel_during_first_upload, times=1)
    page.click("#btnCImg")
    expect(panel.locator("[data-batch-results] a[download]")).to_have_count(1, timeout=EXPECT_TIMEOUT)
    expect(page.locator("#btnCImg")).to_be_enabled()
    assert sum(url.endswith("/api/compress-image") for url in smoke.requests) == 1
    panel.locator("[data-batch-remove]").last.press("Enter")
    expect(panel.locator("[data-batch-files] li")).to_have_count(1)
    expect(page.locator("#btnCImg")).to_be_focused()   # one picture left: it fills the desk


@pytest.mark.parametrize("mode", ["text", "pdf"])
def test_ocr_immagini_batch_con_download_reale(smoke, base_url, tmp_path, mode):
    import pymupdf
    from PIL import Image, ImageDraw, ImageFont

    labels = ["VERSOCON PRIMA", "VERSOCON SECONDA"]
    paths = []
    for i, label in enumerate(labels, start=1):
        image = Image.new("RGB", (640, 180), "white")
        ImageDraw.Draw(image).text((40, 40), label, fill="black", font=ImageFont.load_default(size=48))
        path = tmp_path / f"scansione {i}.png"
        image.save(path)
        paths.append(str(path))

    page = smoke.page
    expect = playwright_sync.expect
    smoke.goto(base_url)
    smoke.close_welcome()
    open_tool(page, "image-ocr")
    panel = page.locator("#ocrImageBatch")
    page.select_option("#txtImgMode", mode)
    page.select_option("#txtImgLang", "eng")
    page.set_input_files("#txtImgIn", paths)
    page.click("#btnImgOcr")
    expect(panel.locator("[data-batch-results] a[download]")).to_have_count(2, timeout=EXPECT_TIMEOUT)
    assert smoke.update_calls() == []

    with page.expect_download(timeout=EXPECT_TIMEOUT) as event:
        panel.locator("[data-batch-zip]").click()
    with zipfile.ZipFile(event.value.path()) as archive:
        assert len(archive.namelist()) == 2
        for name, label in zip(archive.namelist(), labels):
            data = archive.read(name)
            if mode == "pdf":
                with pymupdf.open(stream=data, filetype="pdf") as document:
                    assert len(document) == 1
                    assert label in document[0].get_text()
            else:
                assert label in data.decode("utf-8")

    if mode == "text":
        panel.locator("[data-batch-remove]").last.click()
        page.click("#btnImgOcr")
        expect(page.locator("#imgOcrTextPreview")).to_contain_text(labels[0], timeout=EXPECT_TIMEOUT)
        expect(page.locator("#imgOcrTextCopy")).to_be_enabled()


def test_confronto_pdf_reale_con_pagina_aggiunta_e_testo_modificato(smoke, base_url, tmp_path):
    import pymupdf

    paths = []
    for name, texts in [("Originale.pdf", ("Cover", "Old amount", "Ending")),
                        ("Revisione.pdf", ("Cover", "Added page", "New amount", "Ending"))]:
        path = tmp_path / name
        with pymupdf.open() as doc:
            for value in texts:
                doc.new_page().insert_text((50, 80), value)
            doc.save(path)
        paths.append(path)
    page = smoke.page
    smoke.goto(base_url)
    smoke.close_welcome()
    page.evaluate("() => window.IC.setLang('en')")
    open_tool(page, "pdf-compare")
    page.set_input_files("#compareOld", paths[0])
    page.set_input_files("#compareNew", paths[1])
    page.locator("#compareRun").press("Enter")
    playwright_sync.expect(page.locator("#compareStatus")).to_contain_text("3 → 4")
    page.locator("#compareChanges button").nth(0).click()
    playwright_sync.expect(page.locator("#compareBefore")).to_have_text("—")
    playwright_sync.expect(page.locator("#compareAfter")).to_have_text("Added page")
    page.locator("#compareChanges button").nth(1).click()
    playwright_sync.expect(page.locator("#compareBefore")).to_have_text("Old amount")
    playwright_sync.expect(page.locator("#compareAfter")).to_have_text("New amount")
    playwright_sync.expect(page.locator("#compareAfter ins")).to_have_text("New")
    page.click("#compareSave")
    playwright_sync.expect(page.locator("#resultsList a[download]")).to_be_visible(timeout=EXPECT_TIMEOUT)


def test_pulizia_pdf_controlla_e_scarica_copia(smoke, base_url, tmp_path):
    import pymupdf

    source = tmp_path / "Revisione #3.pdf"
    with pymupdf.open() as doc:
        pdf_page = doc.new_page()
        pdf_page.insert_text((72, 90), "Visible text")
        pdf_page.insert_text((72, 125), "Searchable OCR", render_mode=3)
        pdf_page.add_text_annot((100, 145), "PRIVATE_REVIEW_NOTE")
        doc.embfile_add("private.txt", b"PRIVATE_ATTACHMENT")
        doc.set_metadata({"author": "PRIVATE_AUTHOR"})
        doc.save(source)

    page = smoke.page
    expect = playwright_sync.expect
    smoke.goto(base_url)
    smoke.close_welcome()
    page.evaluate("() => window.IC.setLang('en')")
    open_tool(page, "pdf-edit")
    page.set_input_files("#edPdfIn", str(source))
    expect(page.locator("#edCanvas")).to_be_visible(timeout=EXPECT_TIMEOUT)
    choose_action(page, "cleanup")
    page.locator("#edCleanupInspect").press("Enter")
    expect(page.locator("#edCleanupStatus")).to_have_text("Metadata blocks: 1 · Attachments: 1 · Annotations: 1")
    page.check("#edCleanupAnnotations")
    page.locator("#btnEdApply").press("Enter")
    expect(page.locator("#edDownload")).to_be_visible(timeout=EXPECT_TIMEOUT)
    with page.expect_download(timeout=EXPECT_TIMEOUT) as event:
        page.click("#edDownload")
    assert event.value.suggested_filename == "Revisione #3_clean.pdf"
    assert not any(url.endswith("/api/pdf-edit-preview") for url in smoke.requests)
    with pymupdf.open(event.value.path()) as clean, pymupdf.open(source) as original:
        assert clean.embfile_count() == 0 and original.embfile_count() == 1
        assert not clean.metadata["author"] and original.metadata["author"] == "PRIVATE_AUTHOR"
        assert list(clean[0].annots()) == []
        assert "Searchable OCR" in clean[0].get_text()


def test_editor_pdf_anteprima_e_live(smoke, base_url, tmp_path: Path):
    import fitz

    pdf = tmp_path / "e2e-doc.pdf"
    doc = fitz.open()
    for n in range(2):
        p = doc.new_page(width=300, height=400)
        p.insert_text((60, 100), f"Pagina {n + 1}", fontsize=20)
    doc.save(pdf)
    doc.close()

    page = smoke.page
    smoke.goto(base_url)
    smoke.close_welcome()
    open_tool(page, "pdf-edit")
    page.set_input_files("#edPdfIn", str(pdf))

    expect = playwright_sync.expect
    expect(page.locator("#edPreview")).to_be_visible(timeout=EXPECT_TIMEOUT)
    expect(page.locator("#edPgLabel")).to_have_text("1 / 2", timeout=EXPECT_TIMEOUT)
    dims = page.evaluate(
        "() => { const c = document.getElementById('edCanvas'); return [c.width, c.height]; }"
    )
    assert dims[0] > 0 and dims[1] > 0

    # La rotazione non ha anteprima server finché non scegli una direzione:
    # l'anteprima live si verifica con la filigrana (azione con parametri attivi).
    choose_action(page, "watermark")
    prev = page.locator("#edPrevImg")
    expect(prev).to_be_visible(timeout=EXPECT_TIMEOUT)
    assert page.evaluate(
        "() => { const i = document.getElementById('edPrevImg');"
        " return i.complete && i.naturalWidth > 0; }"
    )


def test_editor_ruota_e_catena(smoke, base_url, tmp_path: Path):
    """Regressione (2026-09-17): verso unico percepito e rotazione «persa» dopo
    Applica. Copre: verso 270°, anteprima che non ri-applica, doppio click bloccato,
    catena rotate→watermark con rotazione conservata."""
    import fitz

    pdf = tmp_path / "e2e-ruota.pdf"
    doc = fitz.open()
    p = doc.new_page(width=300, height=400)
    p.insert_text((20, 40), "MARK-TOP", fontsize=26)
    doc.save(pdf)
    doc.close()

    page = smoke.page
    smoke.goto(base_url)
    smoke.close_welcome()
    open_tool(page, "pdf-edit")
    page.set_input_files("#edPdfIn", str(pdf))
    expect = playwright_sync.expect
    expect(page.locator("#edPreview")).to_be_visible(timeout=EXPECT_TIMEOUT)

    # verso antiorario con la freccia: applicato e verificato sull'artefatto reale
    choose_action(page, "rotate")
    page.dblclick('#edGrid .leaf[data-page="1"] .box')   # one page, large
    page.click("#edRotLeft")
    expect(page.locator("#edPrevImg")).to_be_visible(timeout=EXPECT_TIMEOUT)
    # coerenza anteprima: canvas e PNG server entrambi orizzontali, PNG non stirato
    m = page.evaluate(
        """() => { const c = document.getElementById('edCanvas');
             const i = document.getElementById('edPrevImg');
             const r = i.getBoundingClientRect();
             return {canvas: [c.width, c.height], nat: [i.naturalWidth, i.naturalHeight],
                     css: [r.width, r.height]}; }"""
    )
    assert m["canvas"][0] > m["canvas"][1], f"canvas non ruotato: {m}"
    assert m["nat"][0] > m["nat"][1], f"PNG server non ruotato: {m}"
    ar_nat = m["nat"][0] / m["nat"][1]
    ar_css = m["css"][0] / m["css"][1]
    assert abs(ar_nat - ar_css) < 0.05, f"PNG stirato: natural {ar_nat:.2f} vs css {ar_css:.2f}"
    page.click("#btnEdApply")
    expect(page.locator("#edDownload")).to_be_visible(timeout=EXPECT_TIMEOUT)
    page.wait_for_timeout(800)
    r = page.request.get(base_url + page.get_attribute("#edDownload", "href"))
    assert r.ok
    out = fitz.open(stream=r.body(), filetype="pdf")
    assert out[0].rotation == 270, f"rotation applicata: {out[0].rotation}"
    out.close()

    # l'anteprima non ri-applica l'azione appena applicata (niente effetto doppio)
    assert page.evaluate("() => document.getElementById('edPrevImg').hidden") is True

    # secondo click senza toccare le frecce: nessuna rotazione doppia, avviso chiaro
    page.click("#btnEdApply")
    page.wait_for_timeout(500)
    msg = page.evaluate("() => window.IC.t('dyn.rot_choose')")
    assert msg in page.locator("#toast").text_content()
    r = page.request.get(base_url + page.get_attribute("#edDownload", "href"))
    out = fitz.open(stream=r.body(), filetype="pdf")
    assert out[0].rotation == 270
    out.close()

    # catena: watermark sul documento ruotato; l'aspetto resta ruotato e la
    # rotazione viene materializzata nel contenuto (/Rotate 0, rect landscape)
    choose_action(page, "watermark")
    page.fill("#edWmText", "VERIFICA-E2E")
    page.click("#btnEdApply")
    page.wait_for_timeout(1500)
    r = page.request.get(base_url + page.get_attribute("#edDownload", "href"))
    out = fitz.open(stream=r.body(), filetype="pdf")
    assert out[0].rotation == 0 and out[0].rect.width > out[0].rect.height
    assert "VERIFICA-E2E" in out[0].get_text()
    out.close()


def _practice(page, base_url) -> dict:
    return {"name": "prova.pdf", "mimeType": "application/pdf",
            "buffer": page.request.get(base_url + "/api/practice-pdf", headers={"X-VersoCon-Lang": "en"}).body()}


def test_select_words_then_redact_and_undo(smoke, base_url):
    """Drag over a line, black it out: that line goes, its neighbours stay, undo brings it back."""
    import pymupdf

    page = smoke.page
    page.set_viewport_size({"width": 1366, "height": 800})
    expect = playwright_sync.expect
    smoke.goto(base_url)
    smoke.close_welcome()
    open_tool(page, "pdf-edit")
    page.set_input_files("#edPdfIn", _practice(page, base_url))
    line = page.locator("#edText span").filter(has_text="Studio Aurora").first
    line.wait_for(timeout=EXPECT_TIMEOUT)
    box = line.bounding_box()
    page.mouse.move(box["x"] + 1, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] + 90, box["y"] + box["height"] / 2 + 3, steps=6)
    page.mouse.up()   # past the end of the line: the rest of the page must stay out of it
    assert "Aurora" in page.evaluate("getSelection().toString()")
    assert "\n" not in page.evaluate("getSelection().toString().trim()")
    page.click('#edBubble [data-bubble="redact"]')
    expect(page.locator("#edDownload")).to_be_visible(timeout=EXPECT_TIMEOUT)
    expect(page.locator("#edLogList li")).to_have_count(1)
    body = page.request.get(base_url + page.get_attribute("#edDownload", "href")).body()
    with pymupdf.open(stream=body, filetype="pdf") as out:
        text = out[0].get_text()
        assert "Aurora" not in text
        assert "Practice quote" in text and "made up" in text
    page.keyboard.press("Control+z")
    expect(page.locator("#edLogList li")).to_have_count(0)
    expect(page.locator("#edText")).to_contain_text("Studio Aurora", timeout=EXPECT_TIMEOUT)


def _named_pdf(name: str) -> dict:
    import pymupdf

    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 90), name, fontsize=20)
        return {"name": f"{name}.pdf", "mimeType": "application/pdf", "buffer": doc.tobytes()}


# The file whose name starts with "slow" is read late, as on a slow disk.
SLOW_FILE = """() => {
  const read = Blob.prototype.arrayBuffer;
  Blob.prototype.arrayBuffer = async function () {
    if ((this.name || "").startsWith("slow")) await new Promise((done) => setTimeout(done, 1500));
    return read.call(this);
  };
}"""


def test_editor_shows_the_last_file_chosen(smoke, base_url):
    """A slower file must not come back on the desk: you would see one PDF and edit another."""
    page = smoke.page
    expect = playwright_sync.expect
    smoke.goto(base_url)
    smoke.close_welcome()
    open_tool(page, "pdf-edit")
    page.evaluate(SLOW_FILE)
    page.set_input_files("#edPdfIn", _named_pdf("slow-old"))
    page.set_input_files("#edPdfIn", _named_pdf("new"))
    text = page.locator("#edText")
    expect(text).to_have_text("new", timeout=EXPECT_TIMEOUT)
    page.wait_for_timeout(2200)
    expect(text).to_have_text("new")
    expect(page.locator("#edCanvas")).to_be_visible()
    expect(page.locator("#edStrip .leaf")).to_have_count(1)


def test_editor_opens_a_file_while_an_edit_is_loading(smoke, base_url):
    """The edited copy arrives after another PDF was opened: the new one stays, without a word on the old one."""
    page = smoke.page
    expect = playwright_sync.expect
    smoke.goto(base_url)
    smoke.close_welcome()
    open_tool(page, "pdf-edit")
    page.set_input_files("#edPdfIn", _named_pdf("slow-old"))
    expect(page.locator("#edText")).to_have_text("slow-old", timeout=EXPECT_TIMEOUT)
    page.evaluate(SLOW_FILE)
    choose_action(page, "cleanup")
    page.locator("#edCleanupAnnotations").check()
    page.click("#btnEdApply")
    expect(page.locator("#edDownload")).to_be_visible(timeout=EXPECT_TIMEOUT)
    page.set_input_files("#edPdfIn", _named_pdf("new"))
    page.click('#deskModes [data-mode="edit"]')
    page.click('#edTools [data-tool="select"]')
    page.wait_for_timeout(2500)
    expect(page.locator("#edText")).to_have_text("new")
    expect(page.locator("#edDownload")).to_be_hidden()
    expect(page.locator("#edLogList li")).to_have_count(0)


def test_new_signature_is_on_screen(smoke, base_url):
    """The signature lands low on the page: the desk scrolls to it instead of looking unchanged."""
    page = smoke.page
    page.set_viewport_size({"width": 1366, "height": 768})
    expect = playwright_sync.expect
    smoke.goto(base_url)
    smoke.close_welcome()
    open_tool(page, "pdf-edit")
    page.set_input_files("#edPdfIn", _practice(page, base_url))
    page.locator("#edText span").first.wait_for(timeout=EXPECT_TIMEOUT)
    page.click('#deskModes [data-mode="sign"]')
    page.fill("#edTxtName", "Laura Bianchi")
    page.click("#btnTxtSign")
    expect(page.locator("#edSigOverlay")).to_be_in_viewport(ratio=1, timeout=EXPECT_TIMEOUT)
    desk = page.locator(".ed-page-wrap")
    seen = desk.evaluate("el => el.scrollTop")
    assert seen > 100
    page.click("#btnEdApply")
    expect(page.locator("#edLogList li")).to_have_count(1, timeout=EXPECT_TIMEOUT)
    page.wait_for_timeout(600)
    assert abs(desk.evaluate("el => el.scrollTop") - seen) < 2   # applied: still looking at the signature
    page.click('#deskModes [data-mode="edit"]')
    expect(page.locator("#edSigOverlay")).to_be_hidden()   # it is on the page now, not floating over every tool
    page.click('#deskModes [data-mode="sign"]')
    expect(page.locator("#edSigOverlay")).to_be_visible()


def test_pages_on_the_table(smoke, base_url):
    import pymupdf

    page = smoke.page
    page.set_viewport_size({"width": 1366, "height": 800})
    expect = playwright_sync.expect
    smoke.goto(base_url)
    smoke.close_welcome()
    open_tool(page, "pdf-edit")
    page.set_input_files("#edPdfIn", _practice(page, base_url))
    page.click('#deskModes [data-mode="pages"]')
    cards = page.locator("#edGrid .leaf")
    expect(cards).to_have_count(3, timeout=EXPECT_TIMEOUT)
    cards.nth(2).locator(".box").drag_to(cards.nth(0).locator(".box"))
    expect(page.locator("#edLogList li")).to_have_count(1, timeout=EXPECT_TIMEOUT)
    page.click('#edGrid .leaf[data-page="2"] [data-card="delete"]')
    expect(cards).to_have_count(2, timeout=EXPECT_TIMEOUT)
    expect(page.locator("#edLogList li")).to_have_count(2)
    with page.expect_download() as saved:
        page.click("#edDownload")
    with pymupdf.open(saved.value.path()) as out:
        assert [sheet.get_text().split("\n")[0] for sheet in out] == ["One page too many", "Notes and delivery"]
