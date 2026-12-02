"""Controllo aggiornamenti — opt-in, consapevole dell'edizione (Store o portable).

Nessuna connessione parte da qui: `check_for_update()` viene chiamata solo su
richiesta esplicita dell'utente (pulsante) o all'avvio se l'utente ha attivato
l'opzione (default OFF, salvata nel browser).

Le copie MSIX di VersoCon usano Microsoft Store. Le altre edizioni
consultano le release GitHub e aprono la pagina di download su richiesta.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import sys
import urllib.request
from urllib.error import URLError

from app import store_updates
from app.version import __version__

RELEASES_API = "https://api.github.com/repos/lupanostefano/versocon/releases/latest"
RELEASES_PAGE = "https://github.com/lupanostefano/versocon/releases"
STORE_URL = "https://apps.microsoft.com/detail/9ngcr80nk3kc"
STORE_URI = "ms-windows-store://pdp/?ProductId=9NGCR80NK3KC"
STORE_PACKAGE_FAMILY = "HikariHasegawa.Versocon_ss5bj4zfjkrk4"
_TIMEOUT_S = 6.0
_ERROR_INSUFFICIENT_BUFFER = 122


class UpdateCheckError(RuntimeError):
    """Controllo aggiornamenti non riuscito: rete assente, HTTP o risposta non valida."""


def is_store_edition() -> bool:
    """Riconosce la famiglia MSIX pubblicata da VersoCon."""
    if not sys.platform.startswith("win"):
        return False
    try:
        fn = ctypes.WinDLL("kernel32", use_last_error=True).GetCurrentPackageFamilyName
        fn.argtypes = [ctypes.POINTER(ctypes.c_uint32), ctypes.c_wchar_p]
        fn.restype = ctypes.c_long
        length = ctypes.c_uint32(0)
        if fn(ctypes.byref(length), None) != _ERROR_INSUFFICIENT_BUFFER:
            return False
        family = ctypes.create_unicode_buffer(length.value)
        return fn(ctypes.byref(length), family) == 0 and family.value == STORE_PACKAGE_FAMILY
    except (AttributeError, OSError):
        return False


def page_url() -> str:
    """Pagina da aprire per aggiornare la copia in uso, in base all'edizione."""
    return STORE_URL if is_store_edition() else RELEASES_PAGE


def open_update_page(open_in_browser) -> str:
    """Open the fixed destination for this distribution channel."""
    url = page_url()
    if url == STORE_URL:
        try:
            os.startfile(STORE_URI)
            return STORE_URI
        except (AttributeError, OSError):
            pass
    open_in_browser(url)
    return url


def _version_tuple(text: str) -> tuple[int, ...]:
    """Converte «v0.3.0» in (0, 3, 0); testo non numerico → tupla vuota."""
    m = re.fullmatch(r"\s*v?([0-9]{1,9}(?:\.[0-9]{1,9}){0,3})\s*", str(text))
    if not m:
        return ()
    parts = tuple(int(p) for p in m.group(1).split("."))
    return parts + (0,) * (4 - len(parts))


def _fetch_latest(timeout: float) -> dict:
    """Ultima release pubblica da GitHub (l'API richiede uno User-Agent)."""
    req = urllib.request.Request(
        RELEASES_API,
        headers={
            "User-Agent": f"VersoCon/{__version__}",
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(1_000_001)
    if len(data) > 1_000_000:
        raise ValueError("GitHub release response too large")
    return json.loads(data)


def check_for_update(timeout: float = _TIMEOUT_S) -> dict:
    """Confronta la versione installata con l'ultima release pubblica.

    Solleva `UpdateCheckError` se la rete o la risposta non sono utilizzabili.
    """
    if is_store_edition():
        try:
            available = store_updates.has_update()
        except store_updates.StoreUpdateError:
            available = None
        return {"current": __version__, "latest": None, "update_available": available, "edition": "store"}

    try:
        data = _fetch_latest(timeout)
    except (URLError, OSError, ValueError) as e:
        raise UpdateCheckError(str(e)) from e
    tag = data.get("tag_name") if isinstance(data, dict) else None
    latest = str(tag or "").strip().removeprefix("v")
    if not _version_tuple(latest):
        raise UpdateCheckError("tag di release non valido")
    return {
        "current": __version__,
        "latest": latest,
        "update_available": _version_tuple(latest) > _version_tuple(__version__),
        "edition": "portable",
    }
