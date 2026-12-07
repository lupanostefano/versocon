"""Map verified OCR, media, Office and DWG engine trees into the frozen bundle."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping

# (variabile d'ambiente, sottocartella in `_internal`)
ENGINE_ENVS = (
    ("VERSOCON_TESSERACT_DIR", "tesseract"),
    ("VERSOCON_FFMPEG_DIR", "ffmpeg"),
    ("VERSOCON_LIBREOFFICE_DIR", "libreoffice"),
    ("VERSOCON_LIBREDWG_DIR", "libredwg"),
)
REQUIRE_ENV = "VERSOCON_REQUIRE_ENGINES"
REQUIRE_DOCUMENT_ENVS = "VERSOCON_REQUIRE_DOCUMENT_ENGINES"
OFFICE_MSVC_RUNTIME = (
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
)
DOCUMENT_FILES = {
    "libreoffice": (
        "program/soffice.com",
        "program/soffice.bin",
        *(f"System64/{name}" for name in OFFICE_MSVC_RUNTIME),
    ),
    "libredwg": ("dwg2dxf.exe", "dwgread.exe"),
}


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() not in ("", "0", "false", "no")


def engine_datas(env: Mapping[str, str] | None = None) -> list[tuple[str, str]]:
    """Coppie `(sorgente, destinazione _internal)` dei motori da impacchettare.

    Lancia `ValueError` se una variabile è impostata ma non è una cartella, o se
    `VERSOCON_REQUIRE_ENGINES` è attivo e nessun motore è disponibile.
    """
    e: Mapping[str, str] = os.environ if env is None else env
    out: list[tuple[str, str]] = []
    for var, dest in ENGINE_ENVS:
        raw = (e.get(var) or "").strip()
        if not raw:
            continue
        p = Path(raw)
        if not p.is_dir():
            raise ValueError(f"{var}={raw} non è una cartella")
        for required in DOCUMENT_FILES.get(dest, ()):
            if not (p / required).is_file():
                raise ValueError(f"{var}: missing {required}")
        out.append((str(p), dest))
        if dest == "libreoffice":
            # The MSI normally installs these beside the Windows system DLLs.
            # Include the same x64 runtime next to both Office launchers instead.
            out.extend((str(p / "System64" / name), "libreoffice/program") for name in OFFICE_MSVC_RUNTIME)
    if _truthy(e.get(REQUIRE_DOCUMENT_ENVS)):
        missing = DOCUMENT_FILES.keys() - {dest for _, dest in out}
        if missing:
            raise ValueError(f"{REQUIRE_DOCUMENT_ENVS}: missing {', '.join(sorted(missing))}")
    if not out and _truthy(e.get(REQUIRE_ENV)):
        raise ValueError(
            f"{REQUIRE_ENV} attivo ma nessun motore: impostare "
            + " e ".join(var for var, _ in ENGINE_ENVS)
        )
    return out
