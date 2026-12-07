"""Verify and render a restricted surface of local DWG drawings."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import base64
import json
import os
from pathlib import Path, PureWindowsPath
import signal
import stat
import subprocess
import tempfile
from threading import BoundedSemaphore
import time
import sys

from converters.cad_process import worker_job
from converters.engines import frozen_engine_path
from converters.proc import NO_WINDOW

MAX_BYTES = 16 * 1024 * 1024
MAX_INTERMEDIATE = 48 * 1024 * 1024
MAX_ENTITIES = 35_000
MAX_FONTS = 8
MAX_FONT_BYTES = 2 * 1024 * 1024
TIMEOUT = 15
TOTAL_TIMEOUT = 24
PAPERS = {"A4": (297, 210), "A3": (420, 297), "A2": (594, 420), "A1": (841, 594), "A0": (1189, 841)}
_KNOWN_VERSIONS = {b"AC1015", b"AC1018", b"AC1021", b"AC1024", b"AC1027", b"AC1032"}
_SLOTS = BoundedSemaphore(1)


class CadError(ValueError):
    """Error identified by a translation key."""


class _Workspace(tempfile.TemporaryDirectory):
    def cleanup(self):
        # Windows may retain a file handle briefly after closing the worker job.
        for attempt in range(6):
            try:
                super().cleanup()
                return
            except PermissionError:
                if os.name != "nt" or attempt == 5:
                    raise
                time.sleep(.1)


@dataclass(frozen=True)
class DrawingSheet:
    layout: str
    paper: str
    width: float
    height: float
    scale: str
    issues: tuple[tuple[str, str], ...]
    pdf: bytes | None = None


def engine_path(configured: str | None = None) -> Path | None:
    if configured is None:
        bundled = frozen_engine_path("libredwg", "dwg2dxf.exe")
        if bundled is not None and (engine := engine_path(str(bundled))) is not None:
            return engine
        configured = os.environ.get("VERSOCON_DWG2DXF")
    if not configured:
        return None
    path = Path(configured)
    if (str(path).startswith(("\\\\", "//")) or not path.is_absolute()
            or path.name.casefold() not in {"dwg2dxf", "dwg2dxf.exe"}):
        return None
    try:
        path = path.resolve(strict=True)
        reader = path.with_name("dwgread" + path.suffix)
        if str(path).startswith(("\\\\", "//")) or not path.is_file() or not reader.is_file():
            return None
        if reader.resolve(strict=True).parent != path.parent:
            return None
        return path
    except (OSError, RuntimeError, ValueError):
        return None


def _run(command: list[str], work: Path, output: Path) -> None:
    environment = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
    environment.update({key: str(work) for key in ("TMP", "TEMP", "TMPDIR", "HOME")})
    with subprocess.Popen(command, cwd=work, env=environment, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          **NO_WINDOW) as process:
        try:
            _decoder_output(process.poll, output)
        finally:
            if process.poll() is None:
                process.kill()


def _decoder_output(poll, output: Path) -> None:
    deadline = time.monotonic() + TIMEOUT
    while True:
        status = poll()
        try:
            info = output.lstat()
        except FileNotFoundError:
            info = None
        if info is not None:
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise CadError("cad.invalid")
            if info.st_size > MAX_INTERMEDIATE:
                raise CadError("cad.limit")
        if status is not None:
            if status or info is None:
                raise CadError("cad.invalid")
            return
        if time.monotonic() >= deadline:
            raise CadError("cad.timeout")
        time.sleep(.025)


def font_key(name: str) -> str | None:
    path = PureWindowsPath(name)
    if (path.name != name or path.is_reserved() or len(name) > 120
            or any(c in '/\\:<>|?*"' or not c.isprintable() for c in name)
            or path.suffix.casefold() not in {".ttf", ".shx"}):
        return None
    return name.casefold()


def inspect(data: bytes, suffix: str, paper: str, fonts=()) -> list[DrawingSheet]:
    if suffix != ".dwg" or len(data) < 32 or data[:6] not in _KNOWN_VERSIONS or paper not in PAPERS:
        raise CadError("cad.invalid")
    if len(data) > MAX_BYTES:
        raise CadError("cad.limit")
    selected = {}
    if len(fonts) > MAX_FONTS:
        raise CadError("cad.font_limit")
    for name, payload in fonts:
        key = font_key(name)
        if not key or key in selected or not payload:
            raise CadError("cad.font_invalid")
        if len(payload) > MAX_FONT_BYTES:
            raise CadError("cad.font_limit")
        selected[key] = payload
    engine = engine_path()
    if engine is None:
        raise CadError("cad.engine")
    if not _SLOTS.acquire(blocking=False):
        raise CadError("cad.busy")
    try:
        with _Workspace(prefix="versocon-dwg-") as directory:
            work = Path(directory)
            (work / "drawing.dwg").write_bytes(data)
            if selected:
                folder = work / "fonts"
                folder.mkdir()
                for key, payload in selected.items():
                    (folder / key).write_bytes(payload)
            return _run_worker(engine, work, paper)
    except CadError:
        raise
    except (OSError, KeyError, ValueError, TypeError) as error:
        raise CadError("cad.invalid") from error
    finally:
        _SLOTS.release()


def _run_worker(engine: Path, work: Path, paper: str) -> list[DrawingSheet]:
    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        command.append(str(Path(__file__).resolve().parents[1] / "run.py"))
    command.extend(("--cad-worker", str(engine), paper))
    cache = work / "ezdxf"
    cache.mkdir()
    (cache / "font_manager_cache.json").write_text('{"version":2,"font-faces":[]}', encoding="utf-8")
    environment = os.environ | {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
                                "XDG_CACHE_HOME": str(work), "XDG_CONFIG_HOME": str(work)}
    report = work / "report.json"
    with subprocess.Popen(command, cwd=work, env=environment, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          start_new_session=os.name != "nt", **NO_WINDOW) as process:
        try:
            with worker_job(process):
                (work / ".ready").touch()
                try:
                    status = process.wait(timeout=TOTAL_TIMEOUT)
                except subprocess.TimeoutExpired as error:
                    raise CadError("cad.timeout") from error
        finally:
            if process.poll() is None:
                if os.name != "nt":
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    process.kill()
    if status or not report.is_file():
        raise CadError("cad.invalid")
    if report.stat().st_size > MAX_INTERMEDIATE:
        raise CadError("cad.limit")
    payload = json.loads(report.read_text(encoding="utf-8"))
    if "error" in payload:
        raise CadError(payload["error"])
    return [DrawingSheet(**(row | {"pdf": base64.b64decode(row["pdf"], validate=True) if row["pdf"] else None}))
            for row in payload["sheets"]]


def worker_main(args: list[str]) -> int:
    """Child-only entry point. The parent grants permission to start decoding."""
    work = Path.cwd()
    if len(args) != 2 or not work.name.startswith("versocon-dwg-") or args[1] not in PAPERS:
        return 2
    deadline = time.monotonic() + 5
    while not (work / ".ready").is_file():
        if time.monotonic() >= deadline:
            return 2
        time.sleep(.025)
    import ezdxf
    from converters.cad_render import _decode, _sheets
    from converters.cad_fonts import ExplicitFonts

    try:
        selected = ExplicitFonts(work / "fonts")
        rows = _sheets(_decode(Path(args[0]), work), args[1], selected)
        if sum(len(row.pdf or b"") for row in rows) > MAX_INTERMEDIATE // 2:
            raise CadError("cad.limit")
        payload = {"sheets": [asdict(row) | {"pdf": base64.b64encode(row.pdf).decode("ascii") if row.pdf else None}
                              for row in rows]}
    except CadError as error:
        payload = {"error": str(error)}
    except (OSError, ezdxf.DXFError, KeyError, ValueError, TypeError, RecursionError, OverflowError):
        payload = {"error": "cad.invalid"}
    (work / "report.json").write_text(json.dumps(payload), encoding="utf-8")
    return 0
