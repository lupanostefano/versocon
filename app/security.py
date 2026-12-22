"""VersoCon — difese per un server HTTP locale.

Il server gira su 127.0.0.1, ma "locale" non vuol dire "fidato": qualsiasi
pagina aperta nel browser dell'utente può tentare richieste verso localhost.

- Host allowlist  -> blocca il DNS rebinding (evil.com risolto su 127.0.0.1).
- Origin check    -> blocca il CSRF sulle richieste che modificano stato: solo
                     la stessa origine (host *e porta*) della pagina dell'app,
                     non un altro servizio locale su localhost.
- Intestazioni    -> CSP stretta (niente script inline né eval: un errore di
                     escape non diventa codice), niente framing, nosniff.
- safe_child      -> impedisce di uscire da OUT_DIR (path traversal, anche con
                     separatori/drive Windows passati come stringa).
"""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

_BASE_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_DEFAULT_PORTS = {"http": 80, "https": 443}

# Gli stili inline restano ammessi (attributi style e <style> generato per la
# stampa); gli script no. blob:/data: servono alle anteprime locali.
CONTENT_SECURITY_POLICY = "; ".join((
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' blob: data:",
    "media-src 'self' blob:",
    "font-src 'self' data:",
    "connect-src 'self' blob:",
    "worker-src 'self'",
    "object-src 'none'",
    "frame-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
))
SECURITY_HEADERS = (
    (b"content-security-policy", CONTENT_SECURITY_POLICY.encode("ascii")),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"same-origin"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cross-origin-resource-policy", b"same-origin"),
)


def allowed_hosts() -> frozenset[str]:
    """Host ammessi. `VERSOCON_EXTRA_HOSTS` (separati da virgola) serve ai test."""
    extra = os.environ.get("VERSOCON_EXTRA_HOSTS", "")
    return _BASE_HOSTS | {h.strip().lower() for h in extra.split(",") if h.strip()}


def _strip_port(hostport: str) -> str:
    hp = hostport.strip().lower()
    if hp.startswith("["):  # IPv6: [::1]:8321
        return hp[1:hp.find("]")] if "]" in hp else hp
    return hp.rsplit(":", 1)[0] if hp.count(":") == 1 else hp


def _host_port(hostport: str, scheme: str) -> int | None:
    """Porta dell'header Host (quella di default dello schema se assente)."""
    hp = hostport.strip()
    tail = hp[hp.find("]") + 1:] if hp.startswith("[") else (hp if hp.count(":") == 1 else "")
    if ":" not in tail:
        return _DEFAULT_PORTS.get(scheme)
    try:
        return int(tail.rsplit(":", 1)[1])
    except ValueError:
        return None


def _same_origin(origin: str, host_header: str, scheme: str, hosts: frozenset[str]) -> bool:
    o = urlsplit(origin)
    if o.scheme != scheme or o.scheme not in _DEFAULT_PORTS or (o.hostname or "").lower() not in hosts:
        return False
    try:
        origin_port = o.port or _DEFAULT_PORTS[o.scheme]
    except (KeyError, ValueError):
        return False
    return origin_port == _host_port(host_header, scheme)


class LocalOnlyMiddleware:
    """Rifiuta Host non locali e Origin estranei (metodi non sicuri)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.hosts = allowed_hosts()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            # Nessuna route WebSocket: rifiutare a monte evita che una futura
            # route salti i controlli Host/Origin qui sotto.
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":  # lifespan
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}

        host = _strip_port(headers.get("host", ""))
        if host not in self.hosts:
            await PlainTextResponse("Invalid host", status_code=400)(scope, receive, send)
            return

        if scope["method"].upper() not in _SAFE_METHODS:
            origin = headers.get("origin")
            # Nessun Origin = client non-browser (curl, test): un processo locale
            # può comunque leggere i file dell'utente, quindi non è un confine.
            if origin is not None and not _same_origin(
                origin, headers.get("host", ""), scope.get("scheme", "http"), self.hosts
            ):
                await PlainTextResponse("Invalid origin", status_code=403)(scope, receive, send)
                return

        async def send_with_headers(message) -> None:
            if message["type"] == "http.response.start":
                present = {k.lower() for k, _ in message.get("headers", [])}
                message["headers"] = list(message.get("headers", [])) + [
                    (k, v) for k, v in SECURITY_HEADERS if k not in present
                ]
            await send(message)

        await self.app(scope, receive, send_with_headers)


def safe_child(base: Path, name: str) -> Path | None:
    """Restituisce `base/name` solo se `name` è un semplice nome di file.

    Rifiuta separatori POSIX e Windows, `:` (unità/ADS), `.`/`..` e qualsiasi
    percorso che, risolto, finisca fuori da `base`. La validazione è fatta con
    la semantica di ENTRAMBI i sistemi, così è identica su Linux e Windows.
    """
    # ":" escluso: su Windows indica unità ("C:") o alternate data stream ("f:s").
    if not name or "\x00" in name or ":" in name:
        return None
    if name in (".", "..") or PurePosixPath(name).name != name or PureWindowsPath(name).name != name:
        return None
    base_r = base.resolve()
    p = (base_r / name).resolve()
    if p.parent != base_r:
        return None
    return p
