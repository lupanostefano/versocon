# VersoCon

<img src="static/logo.png" alt="VersoCon origami dragon" width="112" height="112">

**Convert photos, PDFs, Office files, drawings and videos — 100% on your own machine.**

VersoCon is a desktop file converter with a real PDF editor, built for people who
don't want their documents in someone else's cloud: HEIC photos from your iPhone,
PDFs to edit and sign, scans to clean, Word, Excel and PowerPoint files or 2D DWG
drawings to turn into PDF, videos to convert. Everything runs on `127.0.0.1`, offline,
with no account and no telemetry.

[![Latest release](https://img.shields.io/github/v/release/lupanostefano/versocon?label=release&color=4dabf7)](https://github.com/lupanostefano/versocon/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-4dabf7?logo=mit&logoColor=white)](LICENSE.md)
[![Windows](https://img.shields.io/badge/Windows-10%2F11-0078d6?logo=windows&logoColor=white)](#install)
[![Offline](https://img.shields.io/badge/network-not%20required-2b8a3e)](#privacy-and-security)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776ab?logo=python&logoColor=white)](#from-source)

<p align="center">
  VersoCon is free, with no paid tier. If it saves you time, you can support its development:
  <br>
  <a href="https://ko-fi.com/hikari22"><img src="https://ko-fi.com/img/githubbutton_sm.svg" alt="Buy the developer a coffee on Ko-fi" height="32"></a>
</p>

<p align="center">
  <img src="assets/demo/versocon-demo-0.3.11.gif" alt="VersoCon 0.3.11 demo: Home tool search, a live watermark preview, PDF comparison, batch image compression, Word to PDF and the Manga theme" width="900" height="506">
  <br>
  <a href="https://github.com/lupanostefano/versocon/releases/download/v0.3.11/versocon-demo-0.3.11.mp4">Watch the full-resolution demo (MP4)</a>
</p>

## Why VersoCon

- **Start from Home.** Search for a tool by name, or drop a file to see right away which
  tools accept it.
- **Private by design.** Files are converted on your machine; nothing is uploaded.
  No account, no cloud, no telemetry. The session folder is removed when the app closes.
- **One app instead of five.** Photos, PDFs and video live in the same window:
  convert, edit, compress, OCR, clean scans — no subscription, no watermark, no paywall.
- **PDF editing and review.** Preview supported edits, fill forms, apply a visual
  signature, compare searchable text across two revisions and remove selected hidden
  data from a copy.
- **8 languages, two themes.** Switch between the Pro dashboard and the Manga theme,
  or between Italian, English, Spanish, French, German, Portuguese, Chinese and Japanese,
  without restarting.

## What it does

| Area | Highlights |
|------|------------|
| **Photos** | HEIC / HEIF / JPG / PNG / WebP / BMP / TIFF / GIF → JPEG, PNG, WebP, GIF. Batch up to 500 files, quality slider, max-side resize, animated GIFs preserved. One-click **EXIF/GPS removal** before saving. Download single files or a ZIP. |
| **PDF** | PDF → images · images → PDF · merge · split / extract pages · batch rename · compress (Low / Medium / High) · text extraction and OCR · print selected pages from the preview. |
| **Office → PDF** | DOCX, XLSX and PPTX to PDF with a page-by-page preview, using the bundled LibreOffice engine. |
| **DWG → PDF** | Supported 2D DWG drawings to vector PDF: a preflight shows page size and scale for each sheet and flags fonts, external references or unsupported features before export (bundled LibreDWG). |
| **Tables** | Convert CSV and XLSX in a batch, or extract tables from digital PDFs, with a preview before saving. |
| **Batch compression and OCR** | Set a target size per image or recognize Italian and English text across multiple images. Save individual results or a ZIP. OCR exports text and searchable PDF. |
| **PDF editor** | Pages: rotate, delete, reorder, insert blank, extract. Review: highlight, sticky notes, freehand ink, text, stamps. Privacy: redaction, find & replace (background and rotated text preserved). Document: watermark, Bates numbering, header/footer, PDF forms. Sign: 8 styles generated from your name (script fonts or your initials), or draw your own. Security: password protect/unprotect, searchable PDF. |
| **Scan cleanup** | Straighten tilted scans, remove shadows, adaptive black & white, 4-corner perspective crop — for both photos and scanned PDFs. |
| **Video** | Transcode to MP4 / WebM, extract audio (MP3 / M4A), export animated GIFs. Long jobs show a real progress bar with a cancel button. |
| **Comfort** | Home with tool search, drag & drop, keyboard navigation, WCAG-measured contrast, animated Manga theme or sober Pro theme, 8 languages. |

## Install

### Windows (recommended)

1. Install from [Microsoft Store](https://apps.microsoft.com/detail/9ngcr80nk3kc) to receive updates through the Store.
2. Download `versocon-setup-0.3.11.exe` from [GitHub Releases](https://github.com/lupanostefano/versocon/releases/latest).
3. Or use a package manager:

```powershell
winget install HikariHasegawa.VersoCon     # official Windows package manager (live)
scoop bucket add versocon https://github.com/lupanostefano/bucket
scoop install versocon                      # Scoop, from the author's bucket (live)
```

<details>
<summary><b>Windows shows "Windows protected your PC" — why, and what to check</b></summary>

Windows may display a SmartScreen warning for the unsigned GitHub installer.
Verify the SHA-256 against the [Releases page](https://github.com/lupanostefano/versocon/releases/latest).
The v0.3.11 installer SHA-256 is `08aa12dd8967bb1ad7c337e553eabf2fd311bbfa462884017b5a5d3262a6536d`.

The full guide is in [docs/security.md](docs/security.md) (English / Italiano).

</details>

- **Linux** *(from source)*: no ready-made package yet — run `bash install.sh`. Native `.deb`/`.AppImage` builds are on the roadmap.
- **macOS** *(untested)*: the same from-source steps should work; VersoCon has not been tested on macOS yet.

### From source

```bash
git clone https://github.com/lupanostefano/versocon.git
cd versocon
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # Linux / macOS
pip install --upgrade pip
pip install -r requirements.txt
```

Setup scripts (Windows / Linux) also install Tesseract for OCR:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1     # Windows
```

```bash
bash install.sh                                            # Linux / macOS
```

### Running

```bash
python run.py              # desktop window (pywebview), or browser if unavailable
python run.py --browser    # force the default browser
# or without pywebview:
python -m uvicorn app.main:app --host 127.0.0.1 --port 8321
# then open http://127.0.0.1:8321
```

## Requirements

- **Windows 10/11 x64** for the installer and the Microsoft Store edition. Both include
  every engine: Tesseract (Italian and English OCR), ffmpeg, LibreOffice and LibreDWG.
- **Python 3.11+** to run from source (base dependencies in [requirements.txt](requirements.txt)).
  From source, these engines are optional and detected automatically in PATH, WinGet,
  Chocolatey, Scoop and standard install folders:
  - `ffmpeg` — video conversion, audio extraction, GIF export.
  - `Tesseract` — OCR and searchable PDFs.
- **Office and DWG engines from source**: choose a local LibreOffice (`soffice`) and LibreDWG
  (`dwg2dxf`) in the app, or set `VERSOCON_OFFICE_CMD` and `VERSOCON_DWG2DXF`.

## Privacy and security

- The app listens only on `127.0.0.1` and validates every request (CSRF / DNS-rebinding
  protection, no path traversal); conversion never calls the network.
- The **update check is off by default**: when enabled it only asks GitHub for the latest
  version number and tells you if something newer exists.
- Output files are written to a temporary session folder and deleted when the app closes.
- Details and verification steps: [docs/security.md](docs/security.md).

## Project structure

```
versocon/
├─ app/            # FastAPI: API endpoints, jobs, security, update check
├─ converters/     # conversion engines (images, documents, video, PDF, signature, scan)
├─ static/         # frontend HTML+CSS+JS (no build step) + vendor (pdf.js)
├─ assets/         # fonts, logo, demo GIF
├─ packaging/      # PyInstaller spec, icons, Inno Setup, MSIX
├─ tests/          # pytest suite + real-browser smoke test
├─ run.py          # desktop/browser launcher
└─ PROGRESS.md     # development state & roadmap
```

## Tests

```bash
.venv\Scripts\python -m pytest tests -q   # Windows
python -m pytest tests -q                 # Linux / macOS
```

Real-browser smoke test (Playwright, pinned; excluded from the normal run):

```bash
pip install -r requirements-e2e.txt && python -m playwright install chromium
VERSOCON_E2E=1 python -m pytest tests/test_smoke_e2e.py -q   # Windows: $env:VERSOCON_E2E="1"
```

## Contributing and support

Issues and pull requests are welcome. VersoCon is free, with no paid tier: if it saves
you time, you can [buy the developer a coffee](https://ko-fi.com/hikari22) — thank you.

## License

[MIT](LICENSE.md) — free to use, modify and redistribute.
