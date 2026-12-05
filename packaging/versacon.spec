# -*- mode: python ; coding: utf-8 -*-
"""Spec PyInstaller — VersoCon (on-dire, Windows).

Esecuzione:
    .venv\\Scripts\\pyinstaller packaging\\versacon.spec --noconfirm --clean

Produce:  dist\\Versocon\\Versocon.exe  +  dist\\Versocon\\_internal\\

I motori inclusi (Tesseract, ffmpeg) arrivano dalle variabili
`VERSOCON_TESSERACT_DIR` / `VERSOCON_FFMPEG_DIR` (vedi bundle_engines.py) e
finiscono in `_internal/tesseract` e `_internal/ffmpeg`. Le licenze dei
componenti di terze parti sono in `_internal/licenses` (vedi
packaging/licenses/THIRD-PARTY-NOTICES.txt).
"""
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

sys.path.insert(0, str(SPECPATH))
from bundle_engines import engine_datas  # noqa: E402

ROOT = Path(SPECPATH).parent
STATIC = ROOT / "static"
FONTS  = ROOT / "assets" / "fonts"
LICENSES = ROOT / "packaging" / "licenses"
ICO    = Path(SPECPATH) / "versocon.ico"
WINRT_DATA = collect_data_files("winrt", includes=["**/_table.pywinrt"])
expected_projections = {
    "winrt/windows/foundation",
    "winrt/windows/foundation/collections",
    "winrt/windows/services/store",
}
missing = expected_projections - {Path(destination).as_posix() for _, destination in WINRT_DATA}
if missing:
    raise RuntimeError(f"Missing WinRT projection tables: {', '.join(sorted(missing))}")
for distribution in (
    "winrt-runtime",
    "winrt-Windows.Foundation",
    "winrt-Windows.Foundation.Collections",
    "winrt-Windows.Services.Store",
):
    WINRT_DATA += copy_metadata(distribution)

a = Analysis(
    [str(ROOT / "run.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        (str(STATIC), "static"),
        (str(FONTS),  "assets/fonts"),
        (str(LICENSES), "licenses"),
    ] + engine_datas() + WINRT_DATA + collect_data_files("ezdxf"),

    hiddenimports=[
        "uvicorn.logging",
        "uvicorn.loops",
        "uvicorn.loops.auto",
        "uvicorn.protocols",
        "uvicorn.protocols.http",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan",
        "uvicorn.lifespan.on",
        "uvicorn.lifespan.off",
        "uvicorn._compat",
        "uvicorn._compat.loop",
        "webview",
        "webview.platforms.edgechromium",
        "webview.platforms.winforms",
        "webview.platforms.winforms.gui",
        "winrt.windows.foundation.collections",
        "fastapi",
        "multipart",
        "PIL",
        "PIL.Image",
        "PIL.ImageDraw",
        "PIL.ImageFont",
        "heif",
        "fitz",
        "cv2",
        "numpy",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "IPython", "pytest", "pygments"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Versocon",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,             # nessuna console: app desktop
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ICO),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Versocon",
)
