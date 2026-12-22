"""VersoCon — convertitore di file, GUI web stile anime."""
from __future__ import annotations

import atexit
import io
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import tempfile
import time
import urllib.parse
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path, PureWindowsPath
from typing import Annotated

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from converters import compress as compconv
from converters import documents as docconv
from converters import pdfedit as pdfeditconv
from converters import extract as exconv
from converters import images as imgconv
from converters import office as officeconv
from converters import cad as cadconv
from converters import comparison as cmpconv
from converters import scan as scanconv
from converters import sign as sconv
from converters.practice import practice_pdf
from converters import tabular as tabconv
from converters import tools as toolconv
from converters import video as vidconv
from converters.errors import UserError
from converters.report import OperationCancelled, check_cancelled, report
from converters.safeimage import open_image

from app import constants
from app import store_updates
from app import update as upd
from app.i18n import lang_of, t as T, t_lang
from app.jobs import JobError, JobManager
from app.preferences import Preferences, read_preferences, write_preferences
from app.security import LocalOnlyMiddleware, safe_child
from app.version import __version__


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    yield
    # Avvio via `uvicorn` CLI: su SIGTERM uvicorn ri-solleva il segnale e
    # atexit non gira, quindi puliamo qui. Nell'app desktop provvede atexit.
    shutil.rmtree(OUT_DIR, ignore_errors=True)


app = FastAPI(title="VersoCon", version=__version__, lifespan=_lifespan)
app.add_middleware(LocalOnlyMiddleware)


@app.middleware("http")
async def _no_stale_assets(request, call_next):
    """Gli asset locali vanno sempre rivalidati (ETag → 304 se invariati).

    Senza `Cache-Control` i browser applicano la cache euristica e possono
    servire style.css/app.js vecchi dopo un aggiornamento dell'app."""
    response = await call_next(request)
    if request.method == "GET" and "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-cache"
    return response

BASE_DIR = constants.ROOT
_TMP_ROOT = Path(tempfile.gettempdir())
_STALE_AFTER_S = 72 * 3600
_KEEP_IN_LEGACY = frozenset({"crash.log", "current_url.txt"})


def _purge_stale_outputs() -> None:
    """Rimuove output di sessioni precedenti (crash/kill) e la vecchia cartella
    condivisa `versocon/` delle versioni <= 0.2.4. Best-effort, mai bloccante.

    Su Windows `%TEMP%\\versocon` e `%LOCALAPPDATA%\\Temp\\VersoCon` (usata da
    run.py per crash.log e current_url.txt) sono la STESSA cartella (filesystem
    case-insensitive): quei due file vanno preservati."""
    legacy = _TMP_ROOT / "versocon"
    if legacy.is_dir():
        for item in legacy.iterdir():
            if item.name.lower() in _KEEP_IN_LEGACY:
                continue
            try:
                if item.is_dir() and not item.is_symlink():
                    shutil.rmtree(item, ignore_errors=True)
                else:
                    item.unlink(missing_ok=True)
            except OSError:
                pass
    now = time.time()
    for d in _TMP_ROOT.glob("versocon-*"):
        try:
            if d.is_dir() and now - d.stat().st_mtime > _STALE_AFTER_S:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


_purge_stale_outputs()
# Cartella privata per questa sessione (mkdtemp: nome univoco, permessi 0700).
# Viene cancellata alla chiusura: i file convertiti vivono solo finché l'app è aperta.
OUT_DIR = Path(tempfile.mkdtemp(prefix="versocon-"))
atexit.register(shutil.rmtree, OUT_DIR, ignore_errors=True)
_LOG = logging.getLogger("versocon")
# Job in background (progresso + annullo): stato in memoria, file in OUT_DIR.
JOBS = JobManager(OUT_DIR / "jobs")


def _why(where: Request | str, error: Exception) -> str:
    """Error text for the user (request or language), translated when it has a key."""
    if isinstance(error, UserError):
        lang = where if isinstance(where, str) else lang_of(where)
        params = {name: _why(lang, value) if isinstance(value, UserError) else value
                  for name, value in error.params.items()}
        return t_lang(lang, error.key, params)
    # Controlli tecnici che l'interfaccia non fa scattare: il testo è italiano.
    _LOG.warning("richiesta rifiutata: %s", error)
    lang = where if isinstance(where, str) else lang_of(where)
    return str(error) if lang == "it" else t_lang(lang, "err.options")


def _unexpected(where: Request | str, error: Exception) -> str:
    """Testo per un guasto imprevisto: i dettagli tecnici vanno nel registro."""
    if isinstance(error, UserError):
        return _why(where, error)
    _LOG.error("errore imprevisto", exc_info=error)
    return t_lang(where if isinstance(where, str) else lang_of(where), "err.unexpected")


def _read_capped(uf: UploadFile, limit: int) -> bytes:
    """Legge al massimo limit+1 byte: il chiamante vede comunque len > limit e
    rifiuta, ma un file enorme non viene mai caricato per intero in RAM."""
    return uf.file.read(limit + 1)

VALID_OUT = ("jpeg", "png", "webp", "gif")
MAX_BATCH_FILES = 500
MAX_RENAME_FILE_BYTES = 200 * 1024 * 1024


@app.get("/api/config")
def config():
    supported_in = sorted(imgconv.ACCEPTED_EXT)
    if not imgconv.HEIF_AVAILABLE:
        # HEIC/HEIF non caricabile in questa build/sistema: non prometterlo.
        supported_in = [e for e in supported_in if e not in imgconv.HEIF_EXT]
    return {
        "version": app.version,
        "edition": "store" if upd.is_store_edition() else "portable",
        "supported_in": supported_in,
        "supported_out": list(VALID_OUT),
        "heic_available": imgconv.HEIF_AVAILABLE,
        "documents": {
            "pdf_out": ["jpeg", "png", "webp"],
        },
        "video": {
            "in": sorted(vidconv.VIDEO_IN_EXT),
            "out": ["mp4", "webm"],
            "ffmpeg_available": vidconv.ffmpeg_available(),
        },
        "ocr": exconv.ocr_info(),
        "scan": scanconv.engine_info(),
        "support": {"kofi_url": constants.KOFI_URL},
        "note": "HEIC/HEIF require pillow-heif (installed).",
    }


@app.post("/api/engines/recheck")
def engines_recheck():
    """Rilegge ffmpeg e Tesseract ignorando la cache (bottone «Ricontrolla»).

    Utile quando l'utente installa un motore mentre l'app è già aperta: il
    processo ha ancora il vecchio ambiente e le cache erano negative.
    """
    vidconv._reset_ffmpeg_cache()
    exconv.reset_ocr_cache()
    return {
        "video": {"ffmpeg_available": vidconv.ffmpeg_available()},
        "ocr": exconv.ocr_info(),
    }


def _open_url_in_browser(url: str) -> None:
    """Apre `url` nel browser di sistema senza bloccare la richiesta HTTP."""
    import threading
    import webbrowser

    threading.Thread(target=webbrowser.open, args=(url,), kwargs={"new": 1}, daemon=True).start()


def _open_support_in_browser() -> None:
    _open_url_in_browser(constants.KOFI_URL)


@app.post("/api/support")
def support(request: Request):
    if not constants.KOFI_URL:
        raise HTTPException(503, T(request, "api.support_not_configured"))
    _open_support_in_browser()
    return {"opened": True, "url": constants.KOFI_URL}


@app.post("/api/update-check")
def update_check(request: Request):
    """Check only the distribution channel used by the installed app."""
    try:
        return upd.check_for_update()
    except upd.UpdateCheckError:
        raise HTTPException(502, T(request, "api.update_fail"))


@app.post("/api/update-open")
def update_open():
    """Apre la pagina di aggiornamento dell'edizione in uso (Store o Releases)."""
    return {"opened": True, "url": upd.open_update_page(_open_url_in_browser)}


@app.post("/api/update-install")
def update_install(request: Request):
    """Request Windows consent to install the Store's update for this app."""
    if request.headers.get("X-VersoCon-Update") != "install":
        raise HTTPException(403)
    if not upd.is_store_edition():
        raise HTTPException(404)
    try:
        return {"status": store_updates.install_update()}
    except store_updates.StoreUpdateError:
        return {"status": "unavailable"}


@app.get("/api/preferences")
def desktop_preferences():
    path = getattr(app.state, "preferences_path", None)
    if path is None:
        return None
    return read_preferences(path).model_dump(exclude_none=True)


@app.post("/api/preferences", status_code=204)
def save_desktop_preferences(request: Request, changes: Preferences):
    if request.headers.get("X-VersoCon-Preferences") != "desktop":
        raise HTTPException(403)
    path = getattr(app.state, "preferences_path", None)
    if path is None:
        raise HTTPException(404)
    try:
        write_preferences(path, changes)
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(503) from error


def _sanitize_quality(quality) -> int | None:
    if quality is None or quality == "":
        return None
    try:
        return max(1, min(100, int(quality)))
    except (TypeError, ValueError):
        return None


def _sanitize_max_side(max_side) -> int | None:
    if max_side is None or max_side == "":
        return None
    try:
        v = int(max_side)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _image_size(data: bytes) -> tuple[int, int] | None:
    try:
        with open_image(io.BytesIO(data)) as im:
            return im.size
    except Exception:  # noqa: BLE001 - dimension info is best-effort
        return None


def _upload_size(uf: UploadFile) -> int:
    uf.file.seek(0, os.SEEK_END)
    size = uf.file.tell()
    uf.file.seek(0)
    return size


def _read_upload(request: Request, uf: UploadFile) -> bytes:
    data = _read_capped(uf, 200 * 1024 * 1024)
    name = Path(uf.filename or "").name
    if not data:
        raise HTTPException(400, T(request, "api.file_empty_named", name=name))
    if not imgconv.is_convertible(name):
        raise HTTPException(400, T(request, "api.file_type_unsupported", name=name))
    if len(data) > 200 * 1024 * 1024:
        raise HTTPException(400, T(request, "api.file_200mb_limit", name=name))
    return data


@app.post("/api/convert")
def convert(
    request: Request,
    files: list[UploadFile] = File(...),
    fmt: str = Form("jpeg"),
    quality: int | None = Form(None),
    max_side: int | None = Form(None),
    strip_exif: bool = Form(False),
):
    fmt_l = (fmt or "jpeg").lower().lstrip(".")
    if fmt_l == "jpg":
        fmt_l = "jpeg"
    if fmt_l not in VALID_OUT:
        raise HTTPException(400, T(request, "api.out_format_unsupported", fmt=fmt))
    if not files:
        raise HTTPException(400, T(request, "api.no_files"))
    if len(files) > MAX_BATCH_FILES:
        raise HTTPException(400, T(request, "api.too_many_files", max=MAX_BATCH_FILES, n=len(files)))

    quality = _sanitize_quality(quality)
    max_side = _sanitize_max_side(max_side)

    results = []
    ext = imgconv.output_ext(fmt_l)
    for uf in files:
        name = Path(uf.filename or "").name
        try:
            pages = imgconv.convert_pages(
                _read_upload(request, uf), fmt_l, quality=quality, max_side=max_side, strip_exif=strip_exif
            )
        except HTTPException as e:
            results.append({"name": name, "error": str(e.detail)})
            continue
        except UserError as e:
            results.append({"name": name, "error": _why(request, e)})
            continue
        except Exception:  # noqa: BLE001 - un file guasto non ferma gli altri
            _LOG.exception("conversione immagine")
            results.append({"name": name, "error": T(request, "err.image_unreadable")})
            continue
        for number, out in enumerate(pages, start=1):
            entry = _save_named_output(name, f"-pag{number:02d}" if len(pages) > 1 else "", ext, out)
            dims = _image_size(out)
            if dims:
                entry["width"], entry["height"] = dims
            results.append(entry)

    ok = [r for r in results if "error" not in r]
    if not ok:
        raise HTTPException(422, detail={"message": T(request, "api.all_failed"), "results": results})
    return {"results": results}


@app.post("/api/thumb")
def thumb(request: Request, file: UploadFile = File(...), side: int = Form(640)):
    """Miniatura JPEG di un'immagine che il browser non sa aprire (HEIC, TIFF). Nessun file salvato."""
    name = Path(file.filename or "").name
    if not imgconv.is_convertible(name):
        raise HTTPException(400, T(request, "api.img_format_unsupported", name=name))
    try:
        out = imgconv.thumbnail(_read_capped(file, compconv.MAX_BYTES), max(64, min(1600, side)))
    except (ValueError, OSError, SyntaxError) as e:
        raise HTTPException(400, T(request, "err.image_unreadable_named", name=name)) from e
    return Response(out, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/file/{name}")
def download_file(request: Request, name: str):
    p = safe_child(OUT_DIR, name)
    if p is None or not p.is_file():
        raise HTTPException(404, T(request, "api.file_not_found"))
    # Miniature e anteprime dell'app non sono download: il file resta da salvare.
    if request.headers.get("sec-fetch-dest") != "image" and not request.headers.get("x-versocon-preview"):
        _UNSAVED.pop(p.name, None)
    return FileResponse(p, filename=p.name)


@app.get("/api/download")
def download_zip(request: Request, names: list[str] = Query(...)):
    """Zip dei file indicati: ripetere `names`, o separarli con una virgola.

    Una virgola può far parte del nome: il nome intero, se esiste, ha la precedenza.
    """
    items: list[str] = []
    for value in names:
        path = safe_child(OUT_DIR, value)
        items += [value] if path is not None and path.is_file() else [n.strip() for n in value.split(",") if n.strip()]
    items = [name for name in items if (path := safe_child(OUT_DIR, name)) is not None and path.is_file()]
    if not items:
        raise HTTPException(400, T(request, "api.no_files_specified"))
    return download_selected_zip(request, items)


@app.post("/api/download")
def download_selected_zip(request: Request, names: list[str] = Form(...)):
    """Accept exact filenames and stream a disk-backed ZIP as a native download."""
    if len(names) > MAX_BATCH_FILES:
        raise HTTPException(400, T(request, "api.too_many_names", max=MAX_BATCH_FILES))
    paths = [safe_child(OUT_DIR, name) for name in dict.fromkeys(names)]
    if not paths or any(path is None or not path.is_file() for path in paths):
        raise HTTPException(404, T(request, "api.file_not_found"))

    with tempfile.NamedTemporaryFile(dir=OUT_DIR, prefix=".batch-", suffix=".zip", delete=False) as tmp:
        archive = Path(tmp.name)
    try:
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
            for path in paths:
                zf.write(path, path.name)
    except Exception:
        archive.unlink(missing_ok=True)
        raise
    for path in paths:
        _UNSAVED.pop(path.name, None)
    return FileResponse(
        archive, media_type="application/zip", filename="versocon.zip",
        background=BackgroundTask(archive.unlink, missing_ok=True),
    )


@app.post("/api/convert-pdf-to-images")
def convert_pdf_to_images(
    request: Request,
    file: UploadFile = File(...),
    fmt: str = Form("jpeg"),
    dpi: int | None = Form(None),
    quality: int | None = Form(None),
):
    data = _read_capped(file, docconv.MAX_DOC_BYTES)
    name = Path(file.filename or "").name
    if not data:
        raise HTTPException(400, T(request, "api.file_empty"))
    if len(data) > docconv.MAX_DOC_BYTES:
        raise HTTPException(400, T(request, "api.file_100mb_limit", name=name))
    try:
        ext = docconv.pdf_to_image_ext(fmt)
    except ValueError as e:
        raise HTTPException(400, _why(request, e))
    results: list[dict] = []
    try:
        total = toolconv.pdf_page_count(data)
        digits = max(2, len(str(total)))
        for number, image in enumerate(docconv.iter_pdf_images(data, ext, dpi=dpi, quality=quality), start=1):
            suffix = f"-pag{number:0{digits}d}"
            results.append(_save_named_output(name, suffix, imgconv.output_ext(ext), image))
    except Exception as e:  # noqa: BLE001 - PDF corrotto / non supportato
        for entry in results:
            (OUT_DIR / entry["name"]).unlink(missing_ok=True)
        if isinstance(e, UserError):
            raise HTTPException(400, _why(request, e)) from e
        raise HTTPException(400, T(request, "api.pdf_unreadable", detail=_unexpected(request, e))) from e
    if not results:
        raise HTTPException(422, T(request, "api.no_pages_found"))
    return {"results": results, "pages": len(results)}


@app.post("/api/convert-images-to-pdf")
def convert_images_to_pdf(
    request: Request,
    files: list[UploadFile] = File(...),
    max_side: int | None = Form(None),
    page: str = Form("image"),
    margin: float = Form(0),
):
    if not files:
        raise HTTPException(400, T(request, "api.no_files"))
    if len(files) > docconv.MAX_IMAGES_PER_PDF:
        raise HTTPException(400, T(request, "api.max_images_per_pdf", max=docconv.MAX_IMAGES_PER_PDF, n=len(files)))
    payload = []
    for f in files:
        fname = Path(f.filename or "").name
        if not docconv.image_is_supported(fname):
            raise HTTPException(400, T(request, "api.img_format_unsupported", name=fname))
        size = _upload_size(f)
        if not size:
            raise HTTPException(400, T(request, "api.file_empty_named", name=fname))
        if size > docconv.MAX_DOC_BYTES:
            raise HTTPException(400, T(request, "api.file_100mb_limit", name=fname))
        payload.append((fname, f.file.read))
    ms = None
    if max_side is not None and max_side != "":
        try:
            v = int(max_side)
            ms = v if v > 0 else None
        except (TypeError, ValueError):
            ms = None
    try:
        out = docconv.images_to_pdf(payload, max_side=ms, page=page,
                                    margin=max(0.0, min(72.0, margin)) if math.isfinite(margin) else 0.0)
    except ValueError as e:
        raise HTTPException(400, _why(request, e))
    except Exception as e:  # noqa: BLE001 - PDF generation failure
        raise HTTPException(500, T(request, "api.pdf_gen_failed", detail=_unexpected(request, e)))
    return {
        "results": [_save_named_output("versocon.pdf", "", "pdf", out)],
        "images": len(payload),
    }



def _save_video_upload(request: Request, file: UploadFile, dest_dir: Path | None = None) -> tuple[Path, str]:
    """Copia un upload video su disco a blocchi (mai l'intero file in RAM).

    Restituisce (percorso del temp, nome originale). Il chiamante rimuove il temp.
    """
    vname = Path(file.filename or "").name
    if not vidconv.video_is_supported(vname):
        raise HTTPException(400, T(request, "api.video_format_unsupported", name=vname, exts=", ".join(sorted(vidconv.VIDEO_IN_EXT))))

    # Nome univoco: due conversioni in parallelo non si sovrascrivono il sorgente.
    orig_ext = Path(vname).suffix.lower() or ".mp4"
    fd, src_name = tempfile.mkstemp(prefix=".src-", suffix=orig_ext, dir=str(dest_dir or OUT_DIR))
    src = Path(src_name)
    written = 0
    with os.fdopen(fd, "wb") as out_f:
        while chunk := file.file.read(1024 * 1024):
            written += len(chunk)
            if written > vidconv.MAX_VIDEO_BYTES:
                break
            out_f.write(chunk)
    if written == 0 or written > vidconv.MAX_VIDEO_BYTES:
        src.unlink(missing_ok=True)
        if written == 0:
            raise HTTPException(400, T(request, "api.file_empty"))
        raise HTTPException(400, T(request, "api.file_2gb_limit", name=vname))
    return src, vname


def _video_run(src_name: str, src: Path, out_ext: str, task) -> dict:
    """Esegue un'operazione video con uscita univoca e pulizia del sorgente."""
    dst = None
    try:
        dst = _reserve_output(src_name, "", out_ext)
        task(dst)
        return {"results": [_output_entry(dst, src_name)]}
    except BaseException:
        if dst is not None:
            dst.unlink(missing_ok=True)
        raise
    finally:
        src.unlink(missing_ok=True)


def _video_convert_run(lang: str, src: Path, src_name: str, fmt: str, crf, start=None, end=None,
                       *, progress=None, cancel=None) -> dict:
    """Transcode mp4/webm, condiviso tra endpoint sincrono e job."""
    try:
        out_ext = vidconv._out_container(fmt)[0]
    except ValueError as e:
        raise HTTPException(400, _why(lang, e))

    def task(dst):
        try:
            return vidconv.transcode(str(src), str(dst), fmt=fmt, crf=crf, start=start, end=end,
                                     progress=progress, cancel=cancel)
        except OperationCancelled:
            raise
        except vidconv.MissingFfmpegError as e:
            raise HTTPException(503, t_lang(lang, "api.ffmpeg_missing") + str(e))
        except vidconv.VideoTimeoutError as e:
            raise HTTPException(504, t_lang(lang, "api.ffmpeg_timeout") + str(e))
        except ValueError as e:
            raise HTTPException(400, _why(lang, e))
        except Exception as e:  # noqa: BLE001 - failure generica di transcode
            raise HTTPException(500, t_lang(lang, "api.transcode_failed", detail=_unexpected(lang, e)))

    return _video_run(src_name, src, out_ext, task)


def _video_audio_run(lang: str, src: Path, src_name: str, fmt: str, start=None, end=None,
                     *, progress=None, cancel=None) -> dict:
    """Estrazione audio mp3/m4a, condivisa tra endpoint sincrono e job."""
    out_ext = (fmt or "mp3").lower().lstrip(".")
    if out_ext not in vidconv._AUDIO_OUT:
        raise HTTPException(400, t_lang(lang, "api.out_format_unsupported", fmt=fmt))

    def task(dst):
        try:
            return vidconv.extract_audio(str(src), str(dst), fmt=fmt, start=start, end=end,
                                         progress=progress, cancel=cancel)
        except OperationCancelled:
            raise
        except vidconv.MissingFfmpegError as e:
            raise HTTPException(503, t_lang(lang, "api.ffmpeg_missing") + str(e))
        except vidconv.VideoTimeoutError as e:
            raise HTTPException(504, t_lang(lang, "api.ffmpeg_timeout") + str(e))
        except vidconv.NoAudioTrackError as e:
            raise HTTPException(400, t_lang(lang, "api.video_no_audio")) from e
        except ValueError as e:
            raise HTTPException(400, _why(lang, e))
        except Exception as e:  # noqa: BLE001 - failure generica di estrazione
            raise HTTPException(500, t_lang(lang, "api.audio_extract_failed", detail=_unexpected(lang, e)))

    return _video_run(src_name, src, out_ext, task)


def _video_gif_run(lang: str, src: Path, src_name: str, fps, width, start, end,
                   *, progress=None, cancel=None) -> dict:
    """GIF animata, condivisa tra endpoint sincrono e job."""
    def task(dst):
        try:
            return vidconv.video_to_gif(str(src), str(dst), fps=fps, width=width,
                                        start=start, end=end,
                                        progress=progress, cancel=cancel)
        except OperationCancelled:
            raise
        except vidconv.MissingFfmpegError as e:
            raise HTTPException(503, t_lang(lang, "api.ffmpeg_missing") + str(e))
        except vidconv.VideoTimeoutError as e:
            raise HTTPException(504, t_lang(lang, "api.ffmpeg_timeout") + str(e))
        except ValueError as e:
            raise HTTPException(400, _why(lang, e))
        except Exception as e:  # noqa: BLE001 - failure generica GIF
            raise HTTPException(500, t_lang(lang, "api.gif_create_failed", detail=_unexpected(lang, e)))

    return _video_run(src_name, src, "gif", task)


@app.post("/api/convert-video")
def convert_video(
    request: Request,
    file: UploadFile = File(...),
    fmt: str = Form("mp4"),
    crf: int | None = Form(None),
):
    """Transcode di un video verso mp4 (H.264/AAC) o webm (VP9/Vorbis)."""
    src, src_name = _save_video_upload(request, file)
    try:
        return _video_convert_run(lang_of(request), src, src_name, fmt, crf)
    except HTTPException:
        src.unlink(missing_ok=True)
        raise


@app.post("/api/video-audio")
def video_audio(
    request: Request,
    file: UploadFile = File(...),
    fmt: str = Form("mp3"),
):
    """Estrae la traccia audio di un video in mp3 (libmp3lame) o m4a (AAC)."""
    src, src_name = _save_video_upload(request, file)
    try:
        return _video_audio_run(lang_of(request), src, src_name, fmt)
    except HTTPException:
        src.unlink(missing_ok=True)
        raise


@app.post("/api/video-gif")
def video_gif(
    request: Request,
    file: UploadFile = File(...),
    fps: int = Form(10),
    width: int = Form(480),
    start: float | None = Form(None),
    end: float | None = Form(None),
):
    """Crea una GIF animata in loop da un video (palette ottimizzata)."""
    src, src_name = _save_video_upload(request, file)
    try:
        return _video_gif_run(lang_of(request), src, src_name, fps, width, start, end)
    except HTTPException:
        src.unlink(missing_ok=True)
        raise


def _read_pdf_upload(request: Request, uf: UploadFile) -> bytes:
    name = Path(uf.filename or "").name
    if Path(name).suffix.lower() != ".pdf":
        raise HTTPException(400, T(request, "api.file_not_pdf", name=name))
    data = _read_capped(uf, toolconv.MAX_DOC_BYTES)
    if not data:
        raise HTTPException(400, T(request, "api.file_empty_named", name=name))
    if len(data) > toolconv.MAX_DOC_BYTES:
        raise HTTPException(400, T(request, "api.file_100mb_limit", name=name))
    return data


@app.post("/api/pdf-compare")
def compare_pdf_text(request: Request, original: UploadFile = File(...), revised: UploadFile = File(...)):
    """Compare searchable page text in two local PDFs."""
    old = _read_pdf_upload(request, original)
    new = _read_pdf_upload(request, revised)
    try:
        return pdfeditconv.compare_text(old, new)
    except pdfeditconv.PasswordError as e:
        raise HTTPException(400, T(request, "pdf.compare.unlock")) from e
    except ValueError as e:
        raise HTTPException(400, _why(request, e)) from e


@app.post("/api/pdf-compare-report")
def compare_pdf_report(request: Request, original: UploadFile = File(...), revised: UploadFile = File(...)):
    """The same comparison as a PDF: each differing page, before and after, with the changed words marked."""
    names = [Path(uf.filename or "").name for uf in (original, revised)]
    old, new = _read_pdf_upload(request, original), _read_pdf_upload(request, revised)
    words = {key: T(request, "pdf.compare." + key) for key in
             ("title", "original", "revised", "added", "removed", "changed", "unassessed", "same", "page_n")}
    try:
        out = cmpconv.comparison_pdf(pdfeditconv.compare_text(old, new), names, words)
    except pdfeditconv.PasswordError as e:
        raise HTTPException(400, T(request, "pdf.compare.unlock")) from e
    except ValueError as e:
        raise HTTPException(400, _why(request, e)) from e
    return {"results": [_save_named_output(names[1], "_compare", "pdf", out)]}


@app.post("/api/merge-pdfs")
def merge_pdfs(request: Request, files: list[UploadFile] = File(...)):
    """Unisce più PDF in un unico documento (ordine di upload)."""
    if not files:
        raise HTTPException(400, T(request, "api.no_pdfs"))
    if len(files) > toolconv.MAX_PDF_FILES:
        raise HTTPException(400, T(request, "api.max_pdfs", max=toolconv.MAX_PDF_FILES, n=len(files)))
    payload: list[tuple[str, bytes]] = []
    for f in files:
        try:
            payload.append((Path(f.filename or "").name, _read_pdf_upload(request, f)))
        except HTTPException:
            raise
    try:
        out = toolconv.merge_pdfs(payload)
    except ValueError as e:
        raise HTTPException(400, _why(request, e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, T(request, "api.merge_failed", detail=_unexpected(request, e)))
    return {
        "results": [_save_named_output("versocon_merged.pdf", "", "pdf", out)],
        "inputs": len(payload),
        "pages": toolconv.pdf_page_count(out),
    }


@app.post("/api/split-pdf")
def split_pdf(
    request: Request,
    file: UploadFile = File(...),
    pages: str = Form(""),
    separate: bool = Form(False),
    start: int | None = Form(None),
    end: int | None = Form(None),
):
    """Estrae le pagine scritte come "1-3, 7" (o da `start` a `end`).

    Con `separate` crea un PDF per ogni pagina.
    """
    data = _read_pdf_upload(request, file)
    if not pages.strip() and (start is not None or end is not None):
        pages = f"{1 if start is None else start}-{'' if end is None else end}"
    try:
        parts, count, total = toolconv.split_pages(data, pages, separate=separate)
    except ValueError as e:
        raise HTTPException(400, _why(request, e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, T(request, "api.pages_extract_failed", detail=_unexpected(request, e)))
    name = Path(file.filename or "").name
    return {
        "results": [_save_named_output(name, f"_pag{label}", "pdf", out) for label, out in parts],
        "pages": count,
        "total_pages_source": total,
    }


@app.post("/api/rename-preview")
def rename_preview_endpoint(
    request: Request,
    names: list[str] = Form(...),
    mode: str = Form("prefix"),
    value: str = Form(""),
    start: int = Form(1),
    step: int = Form(1),
    sep: str = Form("-"),
    replace: str = Form(""),
):
    """Anteprima della rinomina: restituisce la corrispondenza vecchio→nuovo."""
    if not names:
        raise HTTPException(400, T(request, "api.no_names"))
    if len(names) > MAX_BATCH_FILES:
        raise HTTPException(400, T(request, "api.too_many_names", max=MAX_BATCH_FILES))
    try:
        renamed = toolconv.rename_preview(names, mode=mode, value=value, start=start, step=step,
                                          sep=sep, replace=replace)
    except ValueError as e:
        raise HTTPException(400, _why(request, e))
    return {"mapping": [{"from": o, "to": n} for o, n in zip(names, renamed)]}


@app.post("/api/rename-batch")
def rename_batch(
    request: Request,
    files: list[UploadFile] = File(...),
    mode: str = Form("prefix"),
    value: str = Form(""),
    start: int = Form(1),
    step: int = Form(1),
    sep: str = Form("-"),
    replace: str = Form(""),
):
    """Rinomina un batch di file secondo pattern e restituisce uno ZIP."""
    if not files:
        raise HTTPException(400, T(request, "api.no_files"))
    if len(files) > MAX_BATCH_FILES:
        raise HTTPException(400, T(request, "api.too_many_files", max=MAX_BATCH_FILES, n=len(files)))
    names = [Path(f.filename or "").name for f in files]
    for name, f in zip(names, files):
        size = _upload_size(f)
        if not size:
            raise HTTPException(400, T(request, "api.file_empty_named", name=name))
        if size > MAX_RENAME_FILE_BYTES:
            raise HTTPException(400, T(request, "api.file_200mb_limit", name=name))
    try:
        renamed = toolconv.rename_preview(names, mode=mode, value=value, start=start, step=step,
                                          sep=sep, replace=replace)
    except ValueError as e:
        raise HTTPException(400, _why(request, e))
    # Lo ZIP va su disco a blocchi: in RAM resta un solo blocco alla volta,
    # anche con centinaia di file grandi.
    fd, tmp = tempfile.mkstemp(prefix="rename-", suffix=".zip", dir=OUT_DIR)
    zip_path = Path(tmp)
    try:
        with os.fdopen(fd, "wb") as raw_zip, zipfile.ZipFile(raw_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            for new_name, f in zip(renamed, files):
                with zf.open(new_name, "w", force_zip64=True) as entry:
                    shutil.copyfileobj(f.file, entry, 1024 * 1024)
    except BaseException:
        zip_path.unlink(missing_ok=True)
        raise
    return FileResponse(
        zip_path,
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="versocon_renamed.zip"',
            "X-VersoCon-Rename-Map": urllib.parse.quote(",".join(f"{o}=>{n}" for o, n in zip(names, renamed))),
        },
        background=BackgroundTask(zip_path.unlink, missing_ok=True),
    )


# ──────────────────────────────────────────────────────────────────────────────
# Compressione: immagine + PDF
# ──────────────────────────────────────────────────────────────────────────────
def _reserve_output(name: str, suffix: str, ext: str) -> Path:
    """Create an empty file with a portable name no other result is using."""
    stem = Path(name.replace("\\", "/")).stem
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem)
    stem = stem.encode("utf-8")[:180].decode("utf-8", errors="ignore").strip(" .") or "image"
    if PureWindowsPath(f"{stem}{suffix}.{ext}").is_reserved():
        stem = f"_{stem}"
    base = f"{stem}{suffix}"
    n = 1
    while True:
        dst = OUT_DIR / (f"{base}.{ext}" if n == 1 else f"{base}-{n}.{ext}")
        try:
            dst.open("xb").close()
            return dst
        except FileExistsError:
            n += 1


# Risultati non ancora scaricati {file: sorgente}: alla chiusura verrebbero persi.
_UNSAVED: dict[str, str] = {}


def unsaved_results() -> int:
    """Quanti risultati di questa sessione non sono mai stati scaricati."""
    return sum((OUT_DIR / name).is_file() for name in list(_UNSAVED))


def _output_entry(dst: Path, src: str) -> dict:
    """Result as the interface expects it, with a link that survives any name."""
    _UNSAVED[dst.name] = src
    return {
        "name": dst.name, "src": src, "size": dst.stat().st_size,
        "download": f"/api/file/{urllib.parse.quote(dst.name, safe='')}",
    }


def _save_named_output(name: str, suffix: str, ext: str, data: bytes) -> dict:
    """Save a result without overwriting an earlier one."""
    dst = _reserve_output(name, suffix, ext)
    try:
        dst.write_bytes(data)
    except OSError:
        dst.unlink(missing_ok=True)
        raise
    return _output_entry(dst, name)


@app.post("/api/convert-table")
def convert_table(
    request: Request,
    file: UploadFile = File(...),
    delimiter: str = Form("comma"),
    encoding: str = Form("utf8"),
    sheet: int = Form(1, ge=1),
    page: str = Form("1"),
    numbers: bool = Form(False),
    preview_only: bool = Form(False),
):
    name = Path((file.filename or "").replace("\\", "/")).name
    source = Path(name).suffix.lower().removeprefix(".")
    if source not in {"csv", "xlsx", "pdf"}:
        raise HTTPException(400, T(request, "api.file_type_unsupported", name=name))
    if delimiter not in {*tabconv.DELIMITERS, "auto"} or encoding not in {*tabconv.ENCODINGS, "auto"}:
        raise HTTPException(400, T(request, "table.invalid_options"))
    data = _read_capped(file, tabconv.MAX_BYTES)
    if not data:
        raise HTTPException(400, T(request, "api.file_empty_named", name=name))
    if len(data) > tabconv.MAX_BYTES:
        raise HTTPException(413, T(request, "table.input_limit", max=tabconv.MAX_BYTES >> 20))
    try:
        if preview_only:
            return tabconv.preview(data, source, delimiter, encoding, sheet, page)
        output, ext = tabconv.convert(data, source, delimiter, encoding, sheet, page,
                                      numbers=numbers, lang=lang_of(request))
        empty = tabconv.formulas_without_value(data, sheet) if source == "xlsx" else 0
    except tabconv.TabularError as error:
        raise HTTPException(400, T(request, str(error))) from error
    except UserError as error:
        raise HTTPException(400, _why(request, error)) from error
    except Exception as error:  # Parsing libraries expose different errors for invalid input.
        raise HTTPException(400, T(request, "table.invalid")) from error
    result = _save_named_output(name, "", ext, output)
    if empty:
        result["warning"] = T(request, "table.formulas_empty", n=empty)
    return {"results": [result]}


@app.get("/api/office-engine")
def office_engine():
    return {"available": officeconv.engine_path() is not None}


@app.post("/api/office-to-pdf")
def office_to_pdf(request: Request, file: UploadFile = File(...)):
    name = Path((file.filename or "").replace("\\", "/")).name
    data = _read_capped(file, officeconv.MAX_BYTES)
    if len(data) > officeconv.MAX_BYTES:
        raise HTTPException(413, T(request, "office.limit"))
    try:
        output, detached = officeconv.convert(data, Path(name).suffix.lower())
    except officeconv.OfficeError as error:
        status = {"office.engine": 501, "office.busy": 429, "office.timeout": 504, "office.failed": 422}
        raise HTTPException(status.get(str(error), 400), T(request, str(error))) from error
    result = _save_named_output(name, "", "pdf", output)
    if detached:
        result["warning"] = T(request, "office.detached", n=detached)
    return {"results": [result]}


@app.get("/api/cad-engine")
def cad_engine():
    return {"available": cadconv.engine_path() is not None}


@app.post("/api/cad-inspect")
def cad_inspect(request: Request, file: UploadFile = File(...), paper: str = Form("A4"),
                fonts: list[UploadFile] | None = File(None)):
    name = Path((file.filename or "").replace("\\", "/")).name
    data = _read_capped(file, cadconv.MAX_BYTES)
    if len(data) > cadconv.MAX_BYTES:
        raise HTTPException(413, T(request, "cad.limit"))
    if fonts and len(fonts) > cadconv.MAX_FONTS:
        raise HTTPException(413, T(request, "cad.font_limit"))
    selected = [(font.filename or "", _read_capped(font, cadconv.MAX_FONT_BYTES)) for font in fonts or ()]
    try:
        sheets = cadconv.inspect(data, Path(name).suffix.lower(), paper, selected)
    except cadconv.CadError as error:
        status = {"cad.engine": 501, "cad.busy": 429, "cad.timeout": 504, "cad.limit": 413,
                  "cad.font_limit": 413}
        raise HTTPException(status.get(str(error), 400), T(request, str(error))) from error
    results = []
    for sheet in sheets:
        result = {
            "name": name, "source": name, "layout": sheet.layout, "paper": sheet.paper,
            "width_mm": round(sheet.width, 2), "height_mm": round(sheet.height, 2), "scale": sheet.scale,
            "issues": [{"code": code, "item": item} for code, item in sheet.issues],
        }
        if sheet.pdf is not None:
            output = _save_named_output(name, f"-{len(results) + 1}", "pdf", sheet.pdf)
            result.update(output)
        else:
            result["error"] = T(request, "cad.blocked")
        results.append(result)
    return {"results": results}


@app.post("/api/compress-image")
def compress_image(
    request: Request,
    file: UploadFile = File(...),
    fmt: str = Form("jpeg"),
    quality: int | None = Form(None),
    max_side: int | None = Form(None),
    target_bytes: int | None = Form(None),
    preview: bool = Form(False),
):
    """Comprime un'immagine; target_bytes (se presente) vince su quality.

    Con ``preview`` l'immagine torna nella risposta e nessun file viene salvato."""
    name = Path(file.filename or "").name
    if not compconv.image_is_compressible(name):
        raise HTTPException(400, T(request, "api.img_compress_unsupported", name=name))
    data = _read_capped(file, compconv.MAX_BYTES)
    if not data:
        raise HTTPException(400, T(request, "api.file_empty_named", name=name))
    if len(data) > compconv.MAX_BYTES:
        raise HTTPException(400, T(request, "api.file_100mb_limit", name=name))
    q = _sanitize_quality(quality)
    ms = _sanitize_max_side(max_side)
    tb = None
    if target_bytes is not None and target_bytes != "":
        try:
            tb = int(target_bytes)
            if tb <= 0:
                tb = None
        except (TypeError, ValueError):
            tb = None
    try:
        out, meta = compconv.compress_image(
            data, out_format=fmt, quality=q, max_side=ms, target_bytes=tb
        )
    except ValueError as e:
        raise HTTPException(400, _why(request, e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, T(request, "api.compress_failed", detail=_unexpected(request, e)))
    ext = imgconv.output_ext(meta["format"])
    if preview:
        return Response(out, media_type=f"image/{meta['format']}", headers={"Cache-Control": "no-store"})
    entry = _save_named_output(name, "_c", ext, out)
    src_size = len(data)
    saved_pct = round(100 - (len(out) / src_size * 100)) if src_size else 0
    return {
        "results": [{
            **entry,
            "src_size": src_size,
            "saved_pct": max(0, saved_pct),
            **{k: v for k, v in meta.items() if k != "size"},
        }],
    }


@app.post("/api/compress-pdf")
def compress_pdf(
    request: Request,
    file: UploadFile = File(...),
    level: str = Form("medium"),
):
    """Comprime un PDF (low = min, medium = default, high = max)."""
    name = Path(file.filename or "").name
    if Path(name).suffix.lower() != ".pdf":
        raise HTTPException(400, T(request, "api.file_not_pdf", name=name))
    data = _read_capped(file, compconv.MAX_BYTES)
    if not data:
        raise HTTPException(400, T(request, "api.file_empty_named", name=name))
    if len(data) > compconv.MAX_BYTES:
        raise HTTPException(400, T(request, "api.file_100mb_limit", name=name))
    try:
        out, meta = compconv.compress_pdf(data, level=level)
    except ValueError as e:
        raise HTTPException(400, _why(request, e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, T(request, "api.pdf_compress_failed", detail=_unexpected(request, e)))
    entry = _save_named_output(name, f"_c-{meta['level']}", "pdf", out)
    src_size = len(data)
    saved_pct = round(100 - (len(out) / src_size * 100)) if src_size else 0
    return {
        "results": [{
            **entry, "src_size": src_size,
            "saved_pct": max(0, saved_pct),
            **{k: v for k, v in meta.items() if k != "size"},
        }],
    }


@app.post("/api/pdf-to-text")
def pdf_to_text(
    request: Request,
    file: UploadFile = File(...),
    ocr: str = Form("auto"),
    lang: str = Form("ita"),
    layout: str = Form("page"),
):
    """Estrae il testo da un PDF. `ocr` ∈ {auto, on, off} (default auto).

    Ritorna { pages: [ {page, text, ocr} ], results: [{name,size,download}],
    ocr_available: bool, warning?: str }.
    """
    name = Path(file.filename or "").name
    data = _read_pdf_upload(request, file)
    mode = (ocr or "auto").lower()
    if mode not in ("auto", "on", "off"):
        raise HTTPException(400, T(request, "api.ocr_mode_invalid", mode=ocr))
    lang = (lang or "").strip() or exconv.DEFAULT_OCR_LANG
    ocr_available = exconv.ocr_enabled()
    warning = None
    if mode in ("on", "auto") and not ocr_available:
        warning = T(request, "api.ocr_warning")
    if mode == "on" and not ocr_available:
        raise HTTPException(501, T(request, "api.ocr_not_installed"))
    try:
        pages_text = exconv.extract_text(data, mode=mode, lang=lang, layout=layout)
    except exconv.OcrEngineMissingError as e:
        # in auto con motore assente: degrada a solo nativo (già segnalato in warning)
        if mode == "auto":
            pages_text = exconv.extract_text(data, mode="off", lang=lang, layout=layout)
        else:
            raise HTTPException(501, T(request, "api.ocr_not_installed")) from e
    except ValueError as e:
        raise HTTPException(400, _why(request, e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, T(request, "api.extract_text_failed", detail=_unexpected(request, e)))
    if mode == "on" and warning is None:
        # OCR forzato su pagine che hanno già testo: quello nativo è esatto, l'OCR no.
        native = sum(1 for t in exconv.page_texts(data) if t.strip())
        if native:
            warning = T(request, "api.ocr_forced_native", n=native, total=len(pages_text))

    text = "\n\n".join(t.strip("\n") for t in pages_text if t.strip())

    pages_out = [
        {
            "page": i + 1,
            "text": t,
            "ocr": (mode == "on") or (mode == "auto" and not (t and t.strip()) and ocr_available),
        }
        for i, t in enumerate(pages_text)
    ]
    payload = {
        "pages": pages_out,
        "text": text,
        "results": [_save_named_output(name, "", "txt", text.encode("utf-8"))],
        "ocr_available": ocr_available,
    }
    if warning:
        payload["warning"] = warning
    return payload


@app.post("/api/image-ocr")
def image_ocr(
    request: Request,
    file: UploadFile = File(...),
    mode: str = Form("text"),
    lang: str = Form("ita"),
):
    """OCR di un'immagine (foto o scansione).

    `mode` ∈ {text, pdf}: "text" → .txt con il testo riconosciuto;
    "pdf" → PDF ricercabile (immagine + layer di testo invisibile).
    Ritorna { results: [{name,size,download}], text?, ocr_available }.
    """
    name = Path(file.filename or "").name
    if not compconv.image_is_compressible(name):
        raise HTTPException(400, T(request, "api.file_type_unsupported", name=name))
    data = _read_capped(file, compconv.MAX_BYTES)
    if not data:
        raise HTTPException(400, T(request, "api.file_empty_named", name=name))
    if len(data) > compconv.MAX_BYTES:
        raise HTTPException(400, T(request, "api.file_100mb_limit", name=name))
    m = (mode or "text").strip().lower()
    if m not in ("text", "pdf"):
        raise HTTPException(400, T(request, "api.ocr_output_invalid", mode=mode))
    ocr_lang = (lang or "ita").strip() or "eng"
    try:
        if m == "text":
            text = exconv.ocr_image_file(data, lang=ocr_lang)
        else:
            out = exconv.image_to_searchable_pdf(data, lang=ocr_lang)
    except exconv.OcrEngineMissingError as e:
        raise HTTPException(501, T(request, "api.ocr_not_installed")) from e
    except ValueError as e:
        raise HTTPException(400, _why(request, e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, T(request, "api.extract_text_failed", detail=_unexpected(request, e)))

    if m == "text":
        entry = _save_named_output(name, "", "txt", text.encode("utf-8"))
    else:
        entry = _save_named_output(name, "_ocr", "pdf", out)
    payload = {
        "ocr_available": True,
        "results": [entry],
    }
    if m == "text":
        payload["text"] = text
    return payload


def _read_scan_upload(request: Request, uf: UploadFile) -> bytes:
    """Legge un upload della pulizia scansioni entro il limite di 100 MB."""
    name = Path(uf.filename or "").name
    data = _read_capped(uf, compconv.MAX_BYTES)
    if not data:
        raise HTTPException(400, T(request, "api.file_empty_named", name=name))
    if len(data) > compconv.MAX_BYTES:
        raise HTTPException(400, T(request, "api.file_100mb_limit", name=name))
    return data


def _scan_fmt(lang: str, fmt: str) -> str:
    """Valida il formato immagine di uscita della pulizia scansioni."""
    fmt_l = (fmt or "png").lower().lstrip(".")
    if fmt_l == "jpeg":
        fmt_l = "jpg"
    if fmt_l not in ("png", "jpg"):
        raise HTTPException(400, t_lang(lang, "api.out_format_unsupported", fmt=fmt))
    return fmt_l


def _save_scan_upload(uf: UploadFile, dest: Path, lang: str) -> str | None:
    """Salva su disco un input della scansione; errore già tradotto o None."""
    name = Path(uf.filename or "").name
    written = 0
    too_big = False
    with dest.open("wb") as out_f:
        while chunk := uf.file.read(1024 * 1024):
            written += len(chunk)
            if written > compconv.MAX_BYTES:
                too_big = True
                break
            out_f.write(chunk)
    if too_big:
        dest.unlink(missing_ok=True)
        return t_lang(lang, "api.file_100mb_limit", name=name)
    if written == 0:
        dest.unlink(missing_ok=True)
        return t_lang(lang, "api.file_empty_named", name=name)
    return None


def _scan_clean_core(
    lang: str,
    payload,
    *,
    deskew: bool,
    antishadow: bool,
    binarize: bool,
    corners,
    fmt_l: str,
    quality: int,
    dpi_v: int,
    progress=None,
    cancel=None,
) -> dict:
    """Pulisce ogni input e ritorna { results: [...] }.

    ``payload`` = [(nome, load() -> bytes | None, errore già tradotto | None)].
    Errore per-file dentro i results; 422 se nessun file riesce.
    """
    results = []
    total = len(payload)
    for i, (name, load, err) in enumerate(payload):
        check_cancelled(cancel)
        report(progress, i, total, "files")
        if err:
            results.append({"name": name, "error": err})
            continue
        if not scanconv.is_scan_input(name):
            results.append({"name": name, "error": t_lang(lang, "api.file_type_unsupported", name=name)})
            continue
        try:
            data = load()
            if Path(name).suffix.lower() == ".pdf":
                out = scanconv.clean_pdf(
                    data, deskew=deskew, antishadow=antishadow, binarize=binarize,
                    corners=corners, dpi=dpi_v, progress=progress, cancel=cancel,
                )
                ext = "pdf"
            else:
                out = scanconv.clean_bytes(
                    data, deskew=deskew, antishadow=antishadow, binarize=binarize,
                    corners=corners, fmt=fmt_l, quality=quality, cancel=cancel,
                )
                ext = scanconv.output_ext(fmt_l).lstrip(".")
        except OperationCancelled:
            raise
        except HTTPException as e:
            results.append({"name": name, "error": str(e.detail)})
            continue
        except UserError as e:
            results.append({"name": name, "error": _why(lang, e)})
            continue
        except Exception as e:  # noqa: BLE001 - errore per-file riportato alla UI
            results.append({"name": name, "error": t_lang(lang, "api.scan_clean_failed", detail=_unexpected(lang, e))})
            continue
        results.append(_save_named_output(name, "_clean", ext, out))
        report(progress, i + 1, total, "files")

    ok = [r for r in results if "error" not in r]
    if not ok:
        raise HTTPException(422, detail={"message": t_lang(lang, "api.all_failed"), "results": results})
    return {"results": results}


@app.post("/api/scan-clean")
def scan_clean(
    request: Request,
    files: list[UploadFile] = File(...),
    deskew: bool = Form(True),
    antishadow: bool = Form(False),
    binarize: bool = Form(False),
    corners: str = Form(""),
    fmt: str = Form("png"),
    quality: int | None = Form(None),
    dpi: int | None = Form(None),
):
    """Pulizia scansioni: raddrizza, antishadow, bianco/nero, ritaglio prospettico.

    Accetta una o più immagini (EXIF/HEIC inclusi) e/o PDF scansionati.
    `corners` è una lista JSON di 4 punti [x,y] in percentuale (TL,TR,BR,BL)
    applicata a ogni file. Ritorna { results: [...] } con un file per input:
    PDF pulito per i PDF, PNG/JPEG (`fmt`) per le immagini.
    """
    lang = lang_of(request)
    if not scanconv.available():
        raise HTTPException(501, t_lang(lang, "api.scan_engine_missing"))
    if not files:
        raise HTTPException(400, t_lang(lang, "api.no_files"))
    if len(files) > MAX_BATCH_FILES:
        raise HTTPException(400, t_lang(lang, "api.too_many_files", max=MAX_BATCH_FILES, n=len(files)))
    fmt_l = _scan_fmt(lang, fmt)
    quality = _sanitize_quality(quality)
    dpi_v = max(72, min(600, dpi)) if dpi else 200
    try:
        corner_list = scanconv.parse_corners(_json_or_none(corners, "corners"))
    except ValueError as e:
        raise HTTPException(400, t_lang(lang, "api.scan_corners_invalid")) from e

    payload = [
        (Path(uf.filename or "").name, _scan_loader(request, uf), None)
        for uf in files
    ]
    return _scan_clean_core(
        lang, payload, deskew=deskew, antishadow=antishadow, binarize=binarize,
        corners=corner_list, fmt_l=fmt_l, quality=quality, dpi_v=dpi_v,
    )


def _scan_loader(request: Request, uf: UploadFile):
    """Ritorna una funzione che legge l'upload al momento dell'uso (uno alla volta)."""
    return lambda: _read_scan_upload(request, uf)


def _file_loader(path: Path):
    """Legge il file salvato al momento dell'uso (mai tutti gli input in RAM)."""
    return lambda: path.read_bytes()


# ── Job in background: progresso reale e annullamento ────────────────────────

def _job_progress(job, key: str, unit: str | None):
    """Adattatore converter→job: la fase del converter sceglie etichetta e unità."""
    def cb(done, total, phase=None):
        k, u = key, unit
        if phase == "files":
            k, u = "job.scan", "file"
        elif phase == "pages":
            k, u = "job.scan_page", "page"
        job.progress(done=done, total=total, key=k, unit=u)
    return cb


def _job_http(fn):
    """Esegue il corpo di un job convertendo le HTTPException in JobError."""
    try:
        return fn()
    except HTTPException as e:
        detail = e.detail
        result = None
        if isinstance(detail, dict):
            results = detail.get("results")
            if isinstance(results, list):
                result = {"results": results}
            detail = detail.get("message") or str(detail)
        raise JobError(str(detail), result=result) from e


def _job_payload(request: Request, job) -> dict:
    """Stato del job con messaggio tradotto nella lingua della richiesta."""
    snap = job.snapshot()
    key = snap.pop("message_key")
    params = snap.pop("message_params")
    snap["message"] = t_lang(lang_of(request), key, params) if key else None
    return snap


@app.get("/api/jobs/{job_id}")
def job_status(request: Request, job_id: str):
    """Stato, avanzamento ed eventuale risultato di un job."""
    job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(404, t_lang(lang_of(request), "api.job_not_found"))
    return _job_payload(request, job)


@app.post("/api/jobs/{job_id}/cancel")
def job_cancel(request: Request, job_id: str):
    """Chiede l'annullamento (cooperativo) e ritorna lo stato aggiornato."""
    job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(404, t_lang(lang_of(request), "api.job_not_found"))
    job.request_cancel()
    return _job_payload(request, job)


@app.post("/api/jobs/video-convert", status_code=202)
def job_video_convert(
    request: Request,
    file: UploadFile = File(...),
    fmt: str = Form("mp4"),
    crf: int | None = Form(None),
    start: float | None = Form(None),
    end: float | None = Form(None),
):
    """Avvia in background il transcode video e ritorna {id} per il polling."""
    lang = lang_of(request)
    job = JOBS.create("video-convert", lang, unit="second")
    try:
        src, src_name = _save_video_upload(request, file, dest_dir=job.work_dir)
    except HTTPException:
        JOBS.discard(job)
        raise
    JOBS.start(job, lambda j: _job_http(lambda: _video_convert_run(
        lang, src, src_name, fmt, crf, start, end,
        progress=_job_progress(j, "job.video", "second"), cancel=lambda: j.cancelled,
    )))
    return {"id": job.id}


@app.post("/api/jobs/video-audio", status_code=202)
def job_video_audio(
    request: Request,
    file: UploadFile = File(...),
    fmt: str = Form("mp3"),
    start: float | None = Form(None),
    end: float | None = Form(None),
):
    """Avvia in background l'estrazione audio e ritorna {id} per il polling."""
    lang = lang_of(request)
    job = JOBS.create("video-audio", lang, unit="second")
    try:
        src, src_name = _save_video_upload(request, file, dest_dir=job.work_dir)
    except HTTPException:
        JOBS.discard(job)
        raise
    JOBS.start(job, lambda j: _job_http(lambda: _video_audio_run(
        lang, src, src_name, fmt, start, end,
        progress=_job_progress(j, "job.audio", "second"), cancel=lambda: j.cancelled,
    )))
    return {"id": job.id}


@app.post("/api/jobs/video-gif", status_code=202)
def job_video_gif(
    request: Request,
    file: UploadFile = File(...),
    fps: int = Form(10),
    width: int = Form(480),
    start: float | None = Form(None),
    end: float | None = Form(None),
):
    """Avvia in background la creazione della GIF e ritorna {id} per il polling."""
    lang = lang_of(request)
    job = JOBS.create("video-gif", lang, unit="second")
    try:
        src, src_name = _save_video_upload(request, file, dest_dir=job.work_dir)
    except HTTPException:
        JOBS.discard(job)
        raise
    JOBS.start(job, lambda j: _job_http(lambda: _video_gif_run(
        lang, src, src_name, fps, width, start, end,
        progress=_job_progress(j, "job.gif", "second"), cancel=lambda: j.cancelled,
    )))
    return {"id": job.id}


@app.post("/api/jobs/scan-clean", status_code=202)
def job_scan_clean(
    request: Request,
    files: list[UploadFile] = File(...),
    deskew: bool = Form(True),
    antishadow: bool = Form(False),
    binarize: bool = Form(False),
    corners: str = Form(""),
    fmt: str = Form("png"),
    quality: int | None = Form(None),
    dpi: int | None = Form(None),
):
    """Avvia in background la pulizia scansioni e ritorna {id} per il polling."""
    lang = lang_of(request)
    if not scanconv.available():
        raise HTTPException(501, t_lang(lang, "api.scan_engine_missing"))
    if not files:
        raise HTTPException(400, t_lang(lang, "api.no_files"))
    if len(files) > MAX_BATCH_FILES:
        raise HTTPException(400, t_lang(lang, "api.too_many_files", max=MAX_BATCH_FILES, n=len(files)))
    fmt_l = _scan_fmt(lang, fmt)
    quality = _sanitize_quality(quality)
    dpi_v = max(72, min(600, dpi)) if dpi else 200
    try:
        corner_list = scanconv.parse_corners(_json_or_none(corners, "corners"))
    except ValueError as e:
        raise HTTPException(400, t_lang(lang, "api.scan_corners_invalid")) from e

    job = JOBS.create("scan-clean", lang, total=len(files), unit="file")
    try:
        uploads = []
        for i, uf in enumerate(files):
            name = Path(uf.filename or "").name
            dest = job.work_dir / f"{i:03d}{Path(name).suffix.lower()}"
            err = _save_scan_upload(uf, dest, lang)
            uploads.append((name, None if err else _file_loader(dest), err))
    except Exception:
        JOBS.discard(job)
        raise
    JOBS.start(job, lambda j: _job_http(lambda: _scan_clean_core(
        lang, uploads, deskew=deskew, antishadow=antishadow, binarize=binarize,
        corners=corner_list, fmt_l=fmt_l, quality=quality, dpi_v=dpi_v,
        progress=_job_progress(j, "job.scan", "file"), cancel=lambda: j.cancelled,
    )))
    return {"id": job.id}


def _expand_pages(data: bytes, pages: str) -> list[int]:
    """Pages from the form: JSON ("[1,3]") or as people write them ("1-3, 7")."""
    raw = (pages or "").strip()
    if raw[:1] in ("[", "{", '"'):
        out = json.loads(raw)
        return [out] if isinstance(out, int) else out
    return pdfeditconv.parse_pages(raw, pdfeditconv.page_count(data))


def _json_or_none(raw: str, field: str):
    """Parsa un campo Form JSON opzionale; None se vuoto."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"{field}: JSON non valido") from e


def _save_pdf_output(out: bytes, name: str, suffix: str) -> dict:
    """Salva il PDF modificato in OUT_DIR con nome univoco e payload standard."""
    # Ogni modifica contiene le precedenti: resta da salvare solo l'ultima.
    for earlier in [saved for saved, src in list(_UNSAVED.items()) if src == name]:
        _UNSAVED.pop(earlier, None)
    return {"results": [_save_named_output(name, f"_{suffix}", "pdf", out)]}


class PdfEditForm(BaseModel):
    """Campi Form dell'editor PDF.

    È il contratto HTTP condiviso da `/api/pdf-edit` e `/api/pdf-edit-preview`:
    la preview eredita da questa classe, così i nomi dei campi non possono
    divergere tra le due API (verificato dal test di contratto)."""

    file: UploadFile
    action: str
    # riordino / eliminazione
    order: str = ""                  # JSON lista 1-based, es. "[3,1,2]"
    pages: str = ""                  # JSON lista 1-based, es. "[1,3]" o "2"
    # rotazione
    angle: int = 90
    # watermark
    wm_text: str = ""
    wm_corner: str = "br"
    wm_size: int = 48
    wm_opacity: float = 0.2
    wm_rotate: int = 0
    # firma (immagine: firma disegnata o caricata)
    signature: UploadFile | None = None
    sig_page: int = 1
    # posizionamento: legacy (angolo) oppure manuale (percentuali)
    sig_corner: str = "bl"
    sig_width: float = 2.0
    sig_pos_x: str = ""              # 0-100 (percentuale, centro). se vuoto → usa sig_corner
    sig_pos_y: str = ""
    sig_w_pct: str = ""              # larghezza % pagina
    sig_rot: int = 0                 # gradi
    sig_opacity: float = 100.0       # 0-100
    # editor v2 — testo cercato / annotazioni / testo libero
    page_num: int = 1
    needle: str = ""
    replacement: str = ""
    text_body: str = ""
    anno_kind: str = "highlight"
    note_icon: str = "Note"
    color: str = ""                  # '#rrggbb' (vuoto → default azione)
    annot_opacity: float = 0.35
    anno_rects: str = ""             # JSON {"pagina": [[x,y,w,h], ...]} in % pagina
    x_pct: float = 50.0
    y_pct: float = 50.0
    w_pct: float = 30.0
    h_pct: float = 10.0
    anno_rotate: int = 0
    text_size: float = 12.0
    font_family: str = "helv"
    ink_strokes: str = ""            # JSON [[[x,y],...], ...] in % pagina
    redact_rects: str = ""           # JSON [[x,y,w,h], ...] in % pagina
    redact_fill: str = "#000000"
    replace_fill: str = ""
    # numerazione / intestazione / pagine / moduli
    num_start: int = 1
    num_prefix: str = ""
    num_suffix: str = ""
    num_digits: int = 6
    num_position: str = "br"
    hf_header: str = ""
    hf_footer: str = ""
    hf_position: str = "center"
    hf_size: float = 10.0
    hf_margin: int = 24
    insert_at: int = 1
    insert_count: int = 1
    form_values: str = ""            # JSON {"campo": "valore", ...}
    # sicurezza / OCR (FEAT-B)
    pdf_pw: str = ""                 # password apertura (protect/unprotect)
    pdf_pw_owner: str = ""           # password owner (vuoto → casuale)
    allow_print: bool = True
    allow_copy: bool = True
    allow_modify: bool = False
    ocr_lang: str = "ita"
    ocr_dpi: int = 200
    cleanup_metadata: bool = True
    cleanup_attachments: bool = True
    cleanup_annotations: bool = False


_EDIT_ACTIONS = ("reorder", "delete", "rotate", "watermark", "signature",
                 "annotate", "note", "ink", "stamp", "text", "redact",
                 "replace", "number", "headerfooter", "insertpage",
                 "extract", "form", "protect", "unprotect", "searchable", "cleanup")


def _apply_pdf_edit(request: Request, f: PdfEditForm, data: bytes,
                    info: dict | None = None) -> tuple[str, bytes]:
    """Applica `f.action` ai `data` del PDF e ritorna `(action, pdf_bytes)`.

    Tutto in memoria. Errori come l'endpoint sincrono: ValueError → 400 con il
    messaggio del converter, HTTPException ri-sollevata, altro → 500 tradotto."""
    act = (f.action or "").strip().lower()
    if act not in _EDIT_ACTIONS:
        raise HTTPException(400, T(request, "api.action_invalid", action=f.action))

    try:
        if act == "reorder":
            if not (f.order or "").strip():
                raise ValueError(T(request, "api.order_invalid"))
            try:
                order_list = _expand_pages(data, f.order)
            except json.JSONDecodeError as e:
                raise ValueError(T(request, "api.order_invalid")) from e
            out = pdfeditconv.reorder_pages(data, order_list)
        elif act == "delete":
            try:
                pg = _expand_pages(data, f.pages)
            except json.JSONDecodeError as e:
                raise ValueError(T(request, "api.pages_invalid")) from e
            out = pdfeditconv.delete_pages(data, pg)
        elif act == "rotate":
            try:
                pg = _expand_pages(data, f.pages)
            except json.JSONDecodeError as e:
                raise ValueError(T(request, "api.pages_invalid")) from e
            if not pg:
                pg = list(range(1, pdfeditconv.page_count(data) + 1))
            out = pdfeditconv.rotate_pages(data, pg, angle=f.angle)
        elif act == "watermark":
            if not (f.wm_text or "").strip():
                raise ValueError(T(request, "api.watermark_empty"))
            out = pdfeditconv.watermark_text(
                data, f.wm_text, corner=f.wm_corner.lower(),
                font_size=f.wm_size, opacity=f.wm_opacity, rotate=f.wm_rotate,
            )
        elif act == "signature":
            sig_img = (_read_capped(f.signature, pdfeditconv.MAX_IMAGE_BYTES)
                       if f.signature and f.signature.filename else b"")
            if not sig_img:
                raise ValueError(T(request, "api.signature_missing"))
            # priorità: sig_pos_x/y + sig_w_pct (nuovi) > sig_corner (legacy) > default
            if (f.sig_pos_x or "").strip():
                xp = float(f.sig_pos_x); yp = float(f.sig_pos_y or 85); wp = float(f.sig_w_pct or 30)
            else:
                corner = (f.sig_corner or "bl").lower()
                map_xy = {"tl": (15, 10), "tr": (85, 10), "bl": (15, 90), "br": (85, 90), "center": (50, 50)}
                xp, yp = map_xy.get(corner, (85, 90))
                wp = 30.0  # ~2in su pagina letter è ~30% della larghezza
            out = pdfeditconv.place_signature(
                data, sig_img, page=f.sig_page,
                x_pct=xp, y_pct=yp, width_pct=wp,
                rotation=f.sig_rot, opacity=f.sig_opacity,
            )
        elif act == "annotate":
            marked = _json_or_none(f.anno_rects, "rects")
            by_page = marked if isinstance(marked, dict) else {f.page_num: marked}
            out = data
            for page, boxes in by_page.items():
                out = pdfeditconv.annotate_text(out, page, f.needle, kind=f.anno_kind,
                                                color=f.color, opacity=f.annot_opacity, boxes=boxes)
        elif act == "note":
            out = pdfeditconv.add_note(data, f.page_num, f.x_pct, f.y_pct, f.text_body,
                                       icon=f.note_icon, color=f.color or "#e2382c")
        elif act == "ink":
            strokes = _json_or_none(f.ink_strokes, "strokes")
            by_page = strokes if isinstance(strokes, dict) else {f.page_num: strokes}
            out = data
            for page, page_strokes in by_page.items():
                out = pdfeditconv.add_ink(out, page, page_strokes,
                                          color=f.color or "#e2382c", width=f.text_size)
        elif act == "stamp":
            out = pdfeditconv.add_stamp(data, f.page_num, f.text_body, f.x_pct, f.y_pct,
                                        w_pct=f.w_pct, h_pct=f.h_pct,
                                        color=f.color or "#e2382c",
                                        font_size=f.text_size, rotate=f.anno_rotate)
        elif act == "text":
            out = pdfeditconv.add_text(data, f.page_num, f.text_body, f.x_pct, f.y_pct,
                                       font_size=f.text_size,
                                       color=f.color or "#141210", font=f.font_family)
        elif act == "redact":
            rects = _json_or_none(f.redact_rects, "rects")
            out, report = pdfeditconv.redact_with_report(
                data, needle=f.needle, rects=rects,
                page=(f.page_num if rects else None), fill=f.redact_fill)
            if info is not None:
                info["redaction"] = report
        elif act == "replace":
            out = pdfeditconv.find_replace(data, f.needle, f.replacement,
                                           pages=_expand_pages(data, f.pages), fill=f.replace_fill or None)
        elif act == "number":
            out = pdfeditconv.number_pages(
                data, start=f.num_start, prefix=f.num_prefix, suffix=f.num_suffix,
                digits=f.num_digits, position=f.num_position, font_size=f.text_size,
                color=f.color or "#141210", pages=_expand_pages(data, f.pages),
                margin=f.hf_margin,
            )
        elif act == "headerfooter":
            out = pdfeditconv.header_footer(
                data, header=f.hf_header, footer=f.hf_footer, position=f.hf_position,
                font_size=f.hf_size, color=f.color or "#141210",
                pages=_expand_pages(data, f.pages), margin=f.hf_margin,
                date=time.strftime("%Y-%m-%d"),
            )
        elif act == "insertpage":
            out = pdfeditconv.insert_blank_page(data, at=f.insert_at, count=f.insert_count)
        elif act == "extract":
            out = pdfeditconv.extract_pages(data, _expand_pages(data, f.pages))
        elif act == "protect":
            if not f.pdf_pw:
                raise HTTPException(400, T(request, "api.password_required"))
            out = pdfeditconv.protect(
                data, f.pdf_pw, owner_pw=f.pdf_pw_owner,
                allow_print=f.allow_print, allow_copy=f.allow_copy,
                allow_modify=f.allow_modify,
            )
        elif act == "unprotect":
            try:
                out = pdfeditconv.unprotect(data, f.pdf_pw)
            except pdfeditconv.PasswordError as e:
                raise HTTPException(400, T(request, "api.password_wrong")) from e
        elif act == "cleanup":
            if not (f.cleanup_metadata or f.cleanup_attachments or f.cleanup_annotations):
                raise HTTPException(400, T(request, "api.pdf_cleanup_no_category"))
            out = pdfeditconv.cleanup_hidden_data(
                data, metadata=f.cleanup_metadata, attachments=f.cleanup_attachments,
                annotations=f.cleanup_annotations,
            )
        elif act == "searchable":
            try:
                pg = _expand_pages(data, f.pages) if (f.pages or "").strip() else None
            except json.JSONDecodeError as e:
                raise ValueError(T(request, "api.pages_invalid")) from e
            try:
                out = exconv.searchable_pdf(
                    data, lang=((f.ocr_lang or "ita").strip() or "eng"),
                    dpi=f.ocr_dpi, pages=pg,
                )
            except exconv.OcrEngineMissingError as e:
                raise HTTPException(501, T(request, "api.ocr_not_installed")) from e
        else:  # form
            values = _json_or_none(f.form_values, "form_values")
            if not isinstance(values, dict):
                raise ValueError("form_values: atteso oggetto JSON {campo: valore}")
            out = pdfeditconv.fill_form(data, values)
    except pdfeditconv.CleanupEncryptedError as e:
        raise HTTPException(400, T(request, "api.pdf_cleanup_unlock")) from e
    except ValueError as e:
        raise HTTPException(400, _why(request, e))
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, T(request, "api.editor_failed", detail=_unexpected(request, e)))
    return act, out


def _read_editor_pdf(request: Request, form: PdfEditForm) -> bytes:
    return _read_pdf_upload(request, form.file)


@app.post("/api/pdf-edit")
def api_pdf_edit(request: Request, form: Annotated[PdfEditForm, Form()]):
    """Exécute l'un des outils de l'éditeur et enregistre le PDF résultat."""
    name = Path(form.file.filename or "").name
    data = _read_editor_pdf(request, form)
    info: dict = {}
    act, out = _apply_pdf_edit(request, form, data, info)

    suffix = {"reorder": "re", "delete": "del", "rotate": "rot",
              "watermark": "wm", "signature": "sig", "annotate": "anno",
              "note": "note", "ink": "ink", "stamp": "stamp", "text": "txt",
              "redact": "red", "replace": "repl", "number": "num",
              "headerfooter": "hf", "insertpage": "blank",
              "extract": "extract", "form": "form",
              "protect": "prot", "unprotect": "unlock",
              "searchable": "ocr", "cleanup": "clean"}[act]
    payload = _save_pdf_output(out, name, suffix)
    payload["action"] = act
    payload.update(info)
    return payload


class PdfEditPreviewForm(PdfEditForm):
    """Campi di `/api/pdf-edit` più i parametri di rendering dell'anteprima."""

    page: int = Field(default=1, ge=1)              # pagina da vedere (1-based)
    dpi: int = Field(default=110, ge=30, le=300)    # risoluzione del PNG


@app.post("/api/pdf-edit-preview")
def api_pdf_edit_preview(request: Request, form: Annotated[PdfEditPreviewForm, Form()]):
    """Anteprima live dell'editor PDF.

    Applica `form.action` al PDF TENUTO IN MEMORIA (nessun output salvato) e
    restituisce la pagina `form.page` del risultato come PNG, con header
    `X-Page`/`X-Pages`. Se l'azione riduce le pagine, la pagina richiesta viene
    limitata all'ultima disponibile. Stessi campi Form di `/api/pdf-edit` più
    `page` e `dpi` (30..300)."""
    data = _read_editor_pdf(request, form)
    act, out = _apply_pdf_edit(request, form, data)
    try:
        png, used, total = pdfeditconv.render_page_png(
            out, page=form.page, dpi=form.dpi, password=form.pdf_pw)
    except ValueError as e:
        raise HTTPException(400, _why(request, e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, T(request, "api.editor_failed", detail=_unexpected(request, e)))
    return Response(content=png, media_type="image/png", headers={
        "X-Page": str(used), "X-Pages": str(total), "X-Action": act,
        "Cache-Control": "no-store",
    })


@app.post("/api/pdf-cleanup-info")
def api_pdf_cleanup_info(request: Request, file: UploadFile = File(...)):
    """Inspect document information without returning any sensitive values."""
    data = _read_pdf_upload(request, file)
    try:
        return pdfeditconv.inspect_cleanup(data)
    except pdfeditconv.CleanupEncryptedError as e:
        raise HTTPException(400, T(request, "api.pdf_cleanup_unlock")) from e
    except ValueError as e:
        raise HTTPException(400, _why(request, e)) from e


@app.post("/api/pdf-form-fields")
def api_pdf_form_fields(request: Request, file: UploadFile = File(...)):
    """Elenca i campi modulo di un PDF (per la UI di compilazione)."""
    name = Path(file.filename or "").name
    data = _read_pdf_upload(request, file)
    try:
        return {"fields": pdfeditconv.form_fields(data)}
    except ValueError as e:
        raise HTTPException(400, _why(request, e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, T(request, "api.editor_failed", detail=_unexpected(request, e)))


@app.post("/api/signature-generate")
def api_signature_generate(
    request: Request,
    name: str = Form(...),
    style: str = Form("greatvibes"),
    size: int = Form(96),
    color: str = Form("#000000"),
):
    """Genera una calligrafica PNG da nome+stile+colore (4 font bundled)."""
    try:
        png = sconv.generate(name.strip(), style.lower(), max(24, min(600, size)), color)
    except ValueError as e:
        raise HTTPException(400, _why(request, e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, T(request, "api.sign_gen_failed", detail=_unexpected(request, e)))
    return Response(content=png, media_type="image/png",
                    headers={"Content-Disposition": 'attachment; filename="firm.png"'})


@app.get("/api/signature-styles")
def api_signature_styles():
    """Elenco font calligrafici disponibili (per il selettore UI)."""
    return {"styles": [
        {"key": s.key, "label": s.label, "file": s.file} for s in sconv.list_styles()
    ]}


@app.get("/api/practice-pdf")
def api_practice_pdf(request: Request):
    """The document that the guided tour lets people try things on."""
    return Response(content=practice_pdf(lambda name: T(request, f"practice.{name}")),
                    media_type="application/pdf")


app.mount("/", StaticFiles(directory=str(BASE_DIR / "static"), html=True), name="static")
