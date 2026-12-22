"""Video: transcode verso MP4/WebM, estrazione audio (MP3/M4A) e GIF animata via ffmpeg.

ffmpeg è opzionale: se assente l'app continua a lavorare su tutto il resto e
restituisce un errore 503 chiaro.
"""
from __future__ import annotations

import json
import logging
import math
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import engines
from .errors import UserError
from .proc import NO_WINDOW
from .report import OperationCancelled, report

MAX_VIDEO_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB di input
# Un film può richiedere ore: si interrompe solo se ffmpeg smette di avanzare.
STALL_SECONDS = 300

_LOG = logging.getLogger("versocon")

VIDEO_IN_EXT = {
    ".mp4", ".m4v", ".mov", ".avi", ".mkv", ".webm",
    ".wmv", ".flv", ".mpg", ".mpeg", ".3gp", ".3g2", ".ogg",
}

# formato di uscita -> codec (video/audio) di default.
# mp4: H.264 + AAC (massima compatibilità). webm: VP9 + Opus (open).
_OUT = {
    "mp4": ("libx264", "aac"),
    "webm": ("libvpx-vp9", "libopus"),
}

# formato audio di uscita -> (codec, argomenti extra)
_AUDIO_OUT = {
    "mp3": ("libmp3lame", ["-q:a", "2"]),
    "m4a": ("aac", ["-b:a", "192k", "-movflags", "+faststart"]),
}

MAX_GIF_FPS = 30
MAX_GIF_WIDTH = 1920
MIN_GIF_WIDTH = 64


class MissingFfmpegError(RuntimeError):
    """Il componente ffmpeg incluso non è disponibile o non è avviabile."""


class VideoTimeoutError(RuntimeError):
    """ffmpeg è fermo da troppo tempo."""


class NoAudioTrackError(ValueError):
    """Il video sorgente non contiene una traccia audio."""


def video_is_supported(filename: str) -> bool:
    """True se `filename` ha estensione nota (accetta 'clip.mp4', '.mp4', 'mp4' ecc.)."""
    if not filename:
        return False
    name = filename.strip().lower()
    if name.startswith("."):
        return name in VIDEO_IN_EXT
    return Path(name).suffix in VIDEO_IN_EXT


def _out_container(fmt: str) -> tuple[str, str, str]:
    """Restituisce (estensione, video_codec, audio_codec) per il formato richiesto."""
    o = (fmt or "mp4").lower().lstrip(".")
    if o == "h264":
        o = "mp4"
    if o not in _OUT:
        raise ValueError(f"Formato video di uscita non supportato: {fmt}")
    return (o, *_OUT[o])


_FFMPEG_CACHE: tuple[bool, str | None] | None = None  # (cercata, percorso|None)


def _find_ffmpeg() -> str | None:
    global _FFMPEG_CACHE
    if _FFMPEG_CACHE is not None:
        return _FFMPEG_CACHE[1]
    for p in engines.iter_candidates(("ffmpeg", "ffmpeg.exe")):
        try:
            r = subprocess.run([p, "-version"], capture_output=True, timeout=8, **NO_WINDOW)
        except Exception:  # noqa: BLE001 - stub, timeout, permessi
            continue
        if r.returncode == 0:
            _FFMPEG_CACHE = (True, p)
            return p
    _FFMPEG_CACHE = (True, None)
    return None


def _find_ffprobe(ff: str) -> str | None:
    """ffprobe accanto a ffmpeg oppure nel PATH; None se assente."""
    cand = Path(ff).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
    if cand.is_file():
        return str(cand)
    for p in engines.iter_candidates(("ffprobe", "ffprobe.exe")):
        try:
            if Path(p).is_file():
                return p
        except OSError:
            continue
    return None


def _probe(ff: str, src_path: str) -> dict:
    """Durata e tracce del file (ffprobe); vuoto se non leggibile."""
    probe = _find_ffprobe(ff)
    if not probe:
        return {}
    try:
        r = subprocess.run(
            [probe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(src_path)],
            capture_output=True, timeout=30, **NO_WINDOW,
        )
        return json.loads(r.stdout or b"{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def _duration(info: dict) -> float | None:
    """Secondi totali; None → progresso indeterminato."""
    try:
        value = float(info["format"]["duration"])
    except (KeyError, TypeError, ValueError):
        return None
    return value if value > 0 else None


def _stream(info: dict, kind: str) -> dict | None:
    """Prima traccia di quel tipo (le copertine dei brani non sono video)."""
    for stream in info.get("streams", ()):
        if stream.get("codec_type") == kind and not stream.get("disposition", {}).get("attached_pic"):
            return stream
    return None


class _Watchdog(threading.Thread):
    """Ferma ffmpeg se l'utente annulla o se non avanza più.

    Sta in un thread a parte: se ffmpeg si blocca non scrive nulla, e chi legge
    il suo avanzamento resterebbe in attesa per sempre.
    """

    def __init__(self, proc: subprocess.Popen, cancel) -> None:
        super().__init__(daemon=True)
        self._proc, self._cancel = proc, cancel
        self._done = threading.Event()
        self._last = time.monotonic()
        self.reason = ""

    def check_cancelled(self) -> None:
        if self._cancel is not None and self._cancel():
            raise OperationCancelled()

    def moved(self) -> None:
        self._last = time.monotonic()

    def run(self) -> None:
        while not self._done.wait(0.25):
            if self._cancel is not None and self._cancel():
                self.reason = "cancelled"
            elif time.monotonic() - self._last > STALL_SECONDS:
                self.reason = "stalled"
            if self.reason:
                self._proc.kill()
                return

    def stop(self) -> None:
        self._done.set()
        self.join(timeout=5)


def _pump_progress(proc: subprocess.Popen, watchdog: _Watchdog, progress, total_s: float | None) -> None:
    """Legge le righe di ``-progress pipe:1`` e segnala l'avanzamento reale."""
    total = int(total_s) if total_s else None
    report(progress, 0, total, "seconds")
    position = None
    for raw in proc.stdout:
        watchdog.check_cancelled()
        key, _, value = raw.decode("utf-8", "replace").strip().partition("=")
        if key not in ("out_time_us", "total_size") or value in ("", "N/A") or (key, value) == position:
            continue
        position = (key, value)
        watchdog.moved()
        if key == "out_time_us" and total:
            try:
                report(progress, max(0, min(int(value) // 1_000_000, total)), total, "seconds")
            except ValueError:
                continue


def _run_ffmpeg(
    ff: str,
    args: list[str],
    dst: Path,
    *,
    progress=None,
    cancel=None,
    total_s: float | None = None,
) -> int:
    """Esegue ffmpeg con gli argomenti dati e scrive l'output atomicamente su `dst`.

    Restituisce la dimensione in byte. Un fallimento non lascia file parziali.
    ``progress``/``cancel`` opzionali: avanzamento reale e annullo cooperativo.
    """
    # mkstemp apre l'fd: va chiuso subito, altrimenti su Windows il file resta
    # "in uso" e non possiamo fare rename/mover al termine.
    fd, tmpname = tempfile.mkstemp(suffix=dst.suffix, dir=str(dst.parent))
    os.close(fd)
    tmp = Path(tmpname)
    err = tempfile.TemporaryFile()

    try:
        cmd = [ff, "-y", "-nostdin", "-hide_banner", *args, "-progress", "pipe:1", "-nostats", "-loglevel", "error", str(tmp)]
        try:
            proc = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err, **NO_WINDOW
            )
        except OSError as e:
            raise ValueError(f"ffmpeg non avviabile: {e}") from e
        watchdog = _Watchdog(proc, cancel)
        watchdog.start()
        try:
            _pump_progress(proc, watchdog, progress, total_s)
            code = proc.wait()
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        finally:
            watchdog.stop()
        if watchdog.reason == "cancelled":
            raise OperationCancelled()
        if watchdog.reason == "stalled":
            raise VideoTimeoutError(f"nessun avanzamento per {STALL_SECONDS}s")
        if code != 0:
            err.seek(0)
            tail = err.read().decode("utf-8", "replace").strip()[-600:]
            _LOG.error("ffmpeg codice %s: %s", code, tail)
            if "No space left" in tail:
                raise UserError("err.disk_full", "Spazio su disco esaurito")
            raise UserError("err.video_failed", f"ffmpeg ha fallito (codice {code}) — {tail}")
        if total_s:
            report(progress, int(total_s), int(total_s), "seconds")
        # Spostamento atomico dell'output; su Windows può servire un tentativo in più
        # se un handle (antivirus) trattiene ancora il file.
        last_err: Exception | None = None
        for _ in range(5):
            try:
                tmp.replace(dst)
                break
            except PermissionError as e:  # noqa: PERF203
                last_err = e
                time.sleep(0.2)
        else:
            raise ValueError("Impossibile completare il salvataggio (file occupato sul sistema).") from last_err
    finally:
        err.close()
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return dst.stat().st_size


def _find_ffmpeg_or_raise() -> str:
    ff = _find_ffmpeg()
    if not ff:
        raise MissingFfmpegError(
            "ffmpeg non trovato o non avviabile: il componente incluso risulta "
            "mancante o danneggiato. Reinstalla l'app per ripristinarlo."
        )
    return ff


def _interval(start: float | None, end: float | None, length: float | None) -> tuple[list[str], list[str], float | None]:
    """Argomenti ffmpeg prima e dopo l'ingresso per l'intervallo scelto, con la durata risultante."""
    first = float(start) if start is not None else 0.0
    if not math.isfinite(first) or first < 0:
        raise ValueError("l'inizio deve essere >= 0")
    if end is not None and (not math.isfinite(float(end)) or float(end) <= 0):
        raise ValueError("la fine deve essere > 0")
    if end is not None and float(end) <= first:
        raise UserError("err.gif_range", "La fine deve essere maggiore dell'inizio")
    if first and length and first >= length:
        raise UserError("err.gif_start", f"Il video dura {length:.1f} secondi", seconds=f"{length:.1f}")
    before = ["-ss", str(first)] if first else []
    if end is not None:
        return before, ["-t", str(float(end) - first)], float(end) - first
    return before, [], max(0.1, length - first) if length else None


def transcode(
    src_path: str,
    dst_path: str,
    fmt: str = "mp4",
    crf: int | None = None,
    start: float | None = None,
    end: float | None = None,
    *,
    progress=None,
    cancel=None,
) -> int:
    """Trascode `src_path` in `dst_path` usando ffmpeg e restituisce la dimensione in byte.

    ``progress``/``cancel`` opzionali per il job in background (avanzamento reale
    sui secondi del sorgente, annullo che termina ffmpeg).
    """
    if not Path(src_path).is_file():
        raise ValueError("File sorgente non trovato")

    ext, vcodec, acodec = _out_container(fmt)
    if not Path(dst_path).suffix:
        raise ValueError("Percorso di destinazione senza estensione")
    if Path(dst_path).suffix.lower().lstrip(".") != ext:
        # se l'estensione non corrisponde al formato scelto, costringe quella del formato
        dst_path = str(Path(dst_path).with_suffix("." + ext))

    ff = _find_ffmpeg_or_raise()
    info = _probe(ff, str(src_path))
    video = _stream(info, "video")
    if info and video is None:
        raise UserError("err.video_no_picture", "Il file non contiene immagini video")
    before, after, total = _interval(start, end, _duration(info))
    args = [
        *before, "-i", str(src_path), *after, "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
        "-vf", _picture_filter(video or {}),
        "-c:v", vcodec, *_quality_args(vcodec, 23 if crf is None else int(crf)),
        "-c:a", acodec, "-b:a", "192k" if acodec == "aac" else "160k", "-ac", "2",
    ]
    if ext == "mp4":
        args += ["-movflags", "+faststart"]
    return _run_ffmpeg(ff, args, Path(dst_path), progress=progress, cancel=cancel, total_s=total)


def _quality_args(vcodec: str, crf: int) -> list[str]:
    """La stessa qualità dà un risultato simile nei due formati (scala x264, 0-51)."""
    crf = max(0, min(51, crf))
    if vcodec == "libx264":
        return ["-crf", str(crf), "-preset", "medium"]
    # VP9 usa 0-63 e, senza questi parametri, un solo core e un tetto di bitrate.
    threads = min(16, os.cpu_count() or 4)
    return ["-crf", str(round(crf * 63 / 51 + 3) if crf else 0), "-b:v", "0", "-deadline", "good",
            "-cpu-used", "4", "-row-mt", "1", "-tile-columns", "2", "-threads", str(threads)]


def _picture_filter(video: dict) -> str:
    """Misure pari e colori a 8 bit, che ogni lettore apre; l'HDR diventa SDR."""
    steps = []
    if video.get("color_transfer") in ("smpte2084", "arib-std-b67"):
        steps += ["zscale=t=linear:npl=100", "format=gbrpf32le", "zscale=p=bt709",
                  "tonemap=hable:desat=0", "zscale=t=bt709:m=bt709:r=tv"]
    return ",".join([*steps, "scale=trunc(iw/2)*2:trunc(ih/2)*2", "setsar=1", "format=yuv420p"])


def extract_audio(
    src_path: str,
    dst_path: str,
    fmt: str = "mp3",
    start: float | None = None,
    end: float | None = None,
    *,
    progress=None,
    cancel=None,
) -> int:
    """Estrae la traccia audio di `src_path` in MP3 o M4A e restituisce la dimensione in byte.

    Solleva `NoAudioTrackError` se il sorgente non ha audio (es. video muto).
    """
    if not Path(src_path).is_file():
        raise ValueError("File sorgente non trovato")

    o = (fmt or "mp3").lower().lstrip(".")
    if o not in _AUDIO_OUT:
        raise ValueError(f"Formato audio di uscita non supportato: {fmt}")
    if not Path(dst_path).suffix:
        raise ValueError("Percorso di destinazione senza estensione")
    if Path(dst_path).suffix.lower().lstrip(".") != o:
        dst_path = str(Path(dst_path).with_suffix("." + o))

    ff = _find_ffmpeg_or_raise()
    codec, extra = _AUDIO_OUT[o]
    info = _probe(ff, str(src_path))
    audio = _stream(info, "audio")
    if info and audio is None:
        raise NoAudioTrackError("Il video non contiene una traccia audio.")
    if o == "m4a" and (audio or {}).get("codec_name") == "aac":
        # È già AAC: copiarlo è immediato e non perde nulla.
        codec, extra = "copy", ["-movflags", "+faststart"]
    before, after, total = _interval(start, end, _duration(info))
    args = [*before, "-i", str(src_path), *after, "-map", "0:a:0", "-vn", "-sn", "-dn", "-c:a", codec, *extra]
    try:
        return _run_ffmpeg(ff, args, Path(dst_path), progress=progress, cancel=cancel, total_s=total)
    except ValueError as e:
        msg = str(e).lower()
        if "does not contain any stream" in msg or "matches no streams" in msg:
            raise NoAudioTrackError("Il video non contiene una traccia audio.") from e
        raise


def video_to_gif(
    src_path: str,
    dst_path: str,
    fps: int = 10,
    width: int = 480,
    start: float | None = None,
    end: float | None = None,
    *,
    progress=None,
    cancel=None,
) -> int:
    """Crea una GIF animata in loop (palette ottimizzata) e restituisce la dimensione in byte.

    `start`/`end` (secondi) delimitano l'intervallo da estrarre; `width` è il
    lato largo in px. Con solo `start` si arriva alla fine del video.
    """
    if not Path(src_path).is_file():
        raise ValueError("File sorgente non trovato")
    if not Path(dst_path).suffix:
        raise ValueError("Percorso di destinazione senza estensione")
    if Path(dst_path).suffix.lower() != ".gif":
        dst_path = str(Path(dst_path).with_suffix(".gif"))

    fps = int(fps)
    width = int(width)
    if not 1 <= fps <= MAX_GIF_FPS:
        raise ValueError(f"fps GIF fuori intervallo (1-{MAX_GIF_FPS})")
    if not MIN_GIF_WIDTH <= width <= MAX_GIF_WIDTH:
        raise ValueError(f"larghezza GIF fuori intervallo ({MIN_GIF_WIDTH}-{MAX_GIF_WIDTH})")
    _interval(start, end, None)  # un intervallo sbagliato si segnala anche senza ffmpeg

    ff = _find_ffmpeg_or_raise()
    info = _probe(ff, str(src_path))
    before, after, total = _interval(start, end, _duration(info))
    vf = (
        # mai più larga del video: ingrandire aggiunge solo peso
        f"fps={fps},scale='min({width},iw)':-1:flags=lanczos,"
        "split[s0][s1];[s0]palettegen=stats_mode=diff[p];[s1][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle"
    )
    args = [*before, "-i", str(src_path), *after, "-vf", vf, "-loop", "0"]
    return _run_ffmpeg(
        ff, args, Path(dst_path),
        progress=progress, cancel=cancel, total_s=total,
    )


def ffmpeg_available() -> bool:
    return _find_ffmpeg() is not None


def _reset_ffmpeg_cache() -> None:
    """Svuota la cache del binario (usato dai test per simulare presenza/assenza)."""
    global _FFMPEG_CACHE
    _FFMPEG_CACHE = None
