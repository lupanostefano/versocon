"""Regressioni di sicurezza: path traversal, DNS rebinding, CSRF, limiti upload."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as m
from app.security import _strip_port, safe_child


@pytest.fixture()
def client():
    return TestClient(m.app)


# ── safe_child: identico su Linux e Windows ─────────────────────────────────
@pytest.mark.parametrize("bad", [
    "", ".", "..", "../x", "..\\x", "a/b", "a\\b",
    "C:\\Windows\\win.ini", "C:win.ini", "\server\\share\\f",
    "/etc/passwd", "file.txt:stream", "x\x00.png",
])
def test_safe_child_rejects(tmp_path, bad):
    assert safe_child(tmp_path, bad) is None


def test_safe_child_accepts_plain_name(tmp_path):
    (tmp_path / "foto-1.jpeg").write_bytes(b"x")
    assert safe_child(tmp_path, "foto-1.jpeg") == (tmp_path / "foto-1.jpeg").resolve()


# ── /api/file e /api/download ──────────────────────────────────────────────
@pytest.mark.parametrize("enc", [
    "C:%5CWindows%5Cwin.ini", "..%5C..%5Csecret.txt", "..", "C:win.ini",
])
def test_file_endpoint_blocks_traversal(client, enc):
    r = client.get(f"/api/file/{enc}")
    assert r.status_code == 404


def test_file_endpoint_serves_own_output(client):
    (m.OUT_DIR / "ok.txt").write_text("ciao", encoding="utf-8")
    r = client.get("/api/file/ok.txt")
    assert r.status_code == 200 and r.content == b"ciao"


def test_download_zip_ignores_traversal(client):
    (m.OUT_DIR / "inzip.txt").write_text("a", encoding="utf-8")
    r = client.get("/api/download", params={"names": "inzip.txt,..\\..\\x.txt,C:\\Windows\\win.ini"})
    assert r.status_code == 200
    import io
    import zipfile
    assert zipfile.ZipFile(io.BytesIO(r.content)).namelist() == ["inzip.txt"]


# ── Host / Origin ──────────────────────────────────────────────────────────
def test_foreign_host_rejected(client):
    r = client.get("/api/config", headers={"Host": "evil.example.com"})
    assert r.status_code == 400


@pytest.mark.parametrize("host", ["127.0.0.1:54321", "localhost:8321", "[::1]:9000"])
def test_local_hosts_accepted(client, host):
    assert client.get("/api/config", headers={"Host": host}).status_code == 200


def test_strip_port():
    assert _strip_port("127.0.0.1:1") == "127.0.0.1"
    assert _strip_port("[::1]:1") == "::1"
    assert _strip_port("LOCALHOST") == "localhost"


@pytest.mark.parametrize("origin", ["https://evil.example.com", "null", "file://"])
def test_cross_origin_post_rejected(client, origin):
    r = client.post("/api/support", headers={"Origin": origin})
    assert r.status_code == 403


def test_same_origin_post_passes_middleware(client, monkeypatch):
    monkeypatch.setattr(m, "_open_support_in_browser", lambda: None)
    r = client.post("/api/support", headers={"Host": "127.0.0.1:54321", "Origin": "http://127.0.0.1:54321"})
    assert r.status_code == 200


@pytest.mark.parametrize("origin", [
    "http://127.0.0.1:3000",      # un altro servizio locale, porta diversa
    "http://localhost:3000",
    "https://127.0.0.1:54321",    # schema diverso: porta di default 443
    "http://127.0.0.1",
])
def test_other_local_origin_rejected(client, monkeypatch, origin):
    monkeypatch.setattr(m, "_open_support_in_browser", lambda: pytest.fail("must not run"))
    r = client.post("/api/support", headers={"Host": "127.0.0.1:54321", "Origin": origin})
    assert r.status_code == 403


def test_same_origin_ipv6_and_default_port(client, monkeypatch):
    monkeypatch.setattr(m, "_open_support_in_browser", lambda: None)
    assert client.post("/api/support", headers={"Host": "[::1]:9000", "Origin": "http://[::1]:9000"}).status_code == 200
    assert client.post("/api/support", headers={"Host": "localhost", "Origin": "http://localhost"}).status_code == 200


def test_websocket_rejected_before_routing(client):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/config", headers={"Host": "127.0.0.1:54321"}):
            pass


def test_security_headers_on_page_and_api(client):
    from app.security import CONTENT_SECURITY_POLICY
    for url in ("/", "/api/config"):
        r = client.get(url)
        assert r.status_code == 200
        csp = r.headers["content-security-policy"]
        assert csp == CONTENT_SECURITY_POLICY
        assert "script-src 'self'" in csp and "unsafe-eval" not in csp
        assert "'unsafe-inline'" not in csp.split("script-src", 1)[1].split(";", 1)[0]
        assert "frame-ancestors 'none'" in csp
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["x-frame-options"] == "DENY"


def test_page_has_no_inline_scripts_or_handlers():
    import re
    html = (Path(m.BASE_DIR) / "static" / "index.html").read_text(encoding="utf-8")
    for tag in re.findall(r"<script\b[^>]*>", html, flags=re.I):
        assert "src=" in tag, tag
    assert not re.search(r"\son[a-z]+\s*=", html, flags=re.I)


def test_api_responses_never_expose_local_paths(client):
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, format="PNG")
    r = client.post("/api/convert", files={"files": ("a.png", buf.getvalue(), "image/png")}, data={"fmt": "jpeg"})
    assert r.status_code == 200, r.text
    import json
    assert "path" not in r.json()["results"][0]
    assert json.dumps(str(m.OUT_DIR))[1:-1] not in r.text


def test_cross_origin_get_still_allowed_for_readonly(client):
    # GET cross-origin non può leggere la risposta (niente CORS): resta permesso.
    assert client.get("/api/config", headers={"Origin": "https://evil.example.com"}).status_code == 200


# ── Letture limitate e sorgente video ──────────────────────────────────────
@pytest.mark.parametrize("url,field", [
    ("/api/pdf-to-text", "file"),
    ("/api/pdf-form-fields", "file"),
    ("/api/pdf-edit-preview", "file"),
])
def test_pdf_endpoints_cap_upload(client, monkeypatch, url, field):
    monkeypatch.setattr(m.toolconv, "MAX_DOC_BYTES", 64)
    data = {"action": "rotate"} if "edit" in url else {}
    r = client.post(url, files={field: ("big.pdf", b"%PDF-1.7\n" + b"0" * 200, "application/pdf")}, data=data)
    assert r.status_code == 400
    assert "100 MB" in r.json()["detail"]


def test_read_capped_never_reads_everything():
    import io

    class U:
        file = io.BytesIO(b"x" * 1000)

    assert len(m._read_capped(U(), 10)) == 11


def test_video_source_is_unique_and_removed(client, monkeypatch):
    seen = []

    def fake_transcode(src, dst, fmt="mp4", crf=None, start=None, end=None, *, progress=None, cancel=None):
        seen.append(Path(src))
        assert Path(src).is_file()
        Path(dst).write_bytes(b"out")
        return 3

    monkeypatch.setattr(m.vidconv, "transcode", fake_transcode)
    for _ in range(2):
        r = client.post("/api/convert-video", files={"file": ("clip.mp4", b"data", "video/mp4")},
                        data={"fmt": "mp4"})
        assert r.status_code == 200, r.text
    assert seen[0] != seen[1]
    assert not any(p.exists() for p in seen)


def test_video_limit_enforced_without_full_read(client, monkeypatch):
    monkeypatch.setattr(m.vidconv, "MAX_VIDEO_BYTES", 5)
    r = client.post("/api/convert-video", files={"file": ("clip.mp4", b"0123456789", "video/mp4")},
                    data={"fmt": "mp4"})
    assert r.status_code == 400
    assert not list(m.OUT_DIR.glob(".src-*"))


def test_out_dir_is_private_session_dir():
    assert m.OUT_DIR.name.startswith("versocon-")
    assert m.OUT_DIR.parent == Path(m.tempfile.gettempdir())


def test_purge_stale_outputs(tmp_path, monkeypatch):
    import os
    import time
    monkeypatch.setattr(m, "_TMP_ROOT", tmp_path)
    legacy = tmp_path / "versocon"
    legacy.mkdir()
    (legacy / "firmato.pdf").write_bytes(b"%PDF")
    old = tmp_path / "versocon-old"
    old.mkdir()
    fresh = tmp_path / "versocon-fresh"
    fresh.mkdir()
    t = time.time() - m._STALE_AFTER_S - 60
    os.utime(old, (t, t))
    m._purge_stale_outputs()
    assert not (legacy / "firmato.pdf").exists() and not old.exists() and fresh.exists()


def test_purge_keeps_run_py_logs(tmp_path, monkeypatch):
    # Windows: %TEMP%\\versocon == %LOCALAPPDATA%\\Temp\\VersoCon (run.py) -> non cancellare i log.
    monkeypatch.setattr(m, "_TMP_ROOT", tmp_path)
    legacy = tmp_path / "versocon"
    (legacy / "sub").mkdir(parents=True)
    for n in ("crash.log", "current_url.txt", "vecchio.jpg", ".src.mp4"):
        (legacy / n).write_text("x", encoding="utf-8")
    m._purge_stale_outputs()
    assert sorted(p.name for p in legacy.iterdir()) == ["crash.log", "current_url.txt"]


# ── Rinomina in blocco: ZIP su disco a blocchi, limiti e pulizia ─────────────
def test_rename_batch_streams_exact_bytes_and_cleans_up(client):
    import io
    import os
    import zipfile
    payloads = {"a.bin": os.urandom(3 * 1024 * 1024 + 7), "b.txt": b"ciao"}
    before = set(m.OUT_DIR.glob("rename-*.zip"))
    r = client.post("/api/rename-batch", data={"mode": "prefix", "value": "x-"},
                    files=[("files", (n, d)) for n, d in payloads.items()])
    assert r.status_code == 200, r.text
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        assert {n: zf.read(n) for n in zf.namelist()} == {"x-a.bin": payloads["a.bin"], "x-b.txt": b"ciao"}
    assert set(m.OUT_DIR.glob("rename-*.zip")) == before


def test_rename_batch_limits(client, monkeypatch):
    monkeypatch.setattr(m, "MAX_RENAME_FILE_BYTES", 10)
    r = client.post("/api/rename-batch", files=[("files", ("big.bin", b"0" * 11))])
    assert r.status_code == 400 and "200 MB" in r.json()["detail"]
    monkeypatch.setattr(m, "MAX_BATCH_FILES", 2)
    r = client.post("/api/rename-batch", files=[("files", (f"{i}.txt", b"x")) for i in range(3)])
    assert r.status_code == 400
    assert not list(m.OUT_DIR.glob("rename-*.zip"))


def test_signature_image_read_is_capped(client, monkeypatch):
    import pymupdf
    monkeypatch.setattr(m.pdfeditconv, "MAX_IMAGE_BYTES", 16)
    pdf = pymupdf.open()
    pdf.new_page()
    r = client.post("/api/pdf-edit", data={"action": "signature"},
                    files={"file": ("a.pdf", pdf.tobytes()), "signature": ("s.png", b"\x89PNG" + b"0" * 100)})
    assert r.status_code == 400


# ── Decoder immagini: solo i formati accettati ─────────────────────────────
def test_open_image_refuses_decoders_outside_the_allowlist():
    import io
    from PIL import Image, UnidentifiedImageError
    from converters.safeimage import INPUT_FORMATS, open_image
    buf = io.BytesIO()
    Image.new("1", (4, 4)).save(buf, format="XBM")  # XBM: decoder with a known ReDoS
    with pytest.raises(UnidentifiedImageError):
        open_image(io.BytesIO(buf.getvalue()))
    buf = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buf, format="PNG")
    with open_image(io.BytesIO(buf.getvalue())) as im:
        assert im.format == "PNG" and im.format in INPUT_FORMATS


def test_convert_rejects_disguised_exotic_format(client):
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("1", (4, 4)).save(buf, format="XBM")
    r = client.post("/api/convert", files={"files": ("foto.jpg", buf.getvalue(), "image/jpeg")}, data={"fmt": "png"})
    assert r.status_code in (400, 422)
