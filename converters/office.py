"""Export an OOXML document with a local LibreOffice engine."""
from __future__ import annotations

import io
import os
import signal
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from threading import BoundedSemaphore
from urllib.parse import unquote, urlsplit
from xml.etree.ElementTree import ParseError

import pymupdf
from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from converters.engines import frozen_engine_path
from converters.proc import NO_WINDOW

MAX_BYTES = 16 * 1024 * 1024
MAX_EXPANDED_BYTES = 64 * 1024 * 1024
MAX_OUTPUT_BYTES = 32 * 1024 * 1024
TIMEOUT_SECONDS = 45
FORMATS = {
    ".docx": ("word/document.xml", "wordprocessingml.document", "Office Open XML Text", "writer_pdf_Export"),
    ".xlsx": ("xl/workbook.xml", "spreadsheetml.sheet", "Calc Office Open XML", "calc_pdf_Export"),
    ".pptx": ("ppt/presentation.xml", "presentationml.presentation", "Impress Office Open XML", "impress_pdf_Export"),
}
_SLOTS = BoundedSemaphore(2)
_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_RELS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_OFFICE_RELS = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/",
    "http://purl.oclc.org/ooxml/officeDocument/relationships/",
)
_HYPERLINK_TYPES = {prefix + "hyperlink" for prefix in _OFFICE_RELS}
_MAIN_TYPES = {prefix + "officeDocument" for prefix in _OFFICE_RELS}
_PROFILE = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
  <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
    <prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop>
    <prop oor:name="DisableActiveContent" oor:op="fuse"><value>true</value></prop>
  </item>
</oor:items>
"""


class OfficeError(ValueError):
    """A conversion failure that can be presented in the user's language."""


def engine_path(setting: str | None = None) -> Path | None:
    """Use the packaged engine first, or validate an explicit local selection."""
    if setting is None:
        bundled = frozen_engine_path("libreoffice", "program", "soffice.com")
        if bundled is not None and (engine := engine_path(str(bundled))) is not None:
            return engine
        setting = os.environ.get("VERSOCON_OFFICE_CMD")
    if not setting:
        return None
    path = Path(setting)
    if str(path).startswith(("\\\\", "//")) or path.name.lower() not in {"soffice", "soffice.com", "soffice.exe", "libreoffice"}:
        return None
    try:
        resolved = path.resolve(strict=True) if path.is_absolute() else None
        return resolved if resolved and not str(resolved).startswith(("\\\\", "//")) and resolved.is_file() else None
    except (OSError, RuntimeError, ValueError):
        return None


def _validate_package(data: bytes, suffix: str) -> None:
    part, content, _, _ = FORMATS[suffix]
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = archive.infolist()
        if len(members) > 2048 or sum(member.file_size for member in members) > MAX_EXPANDED_BYTES:
            raise OfficeError("office.limit")
        names = {member.filename for member in members}
        if len({name.casefold() for name in names}) != len(members):
            raise OfficeError("office.invalid")
        if not {part, "[Content_Types].xml", "_rels/.rels"} <= names:
            raise OfficeError("office.invalid")
        for member in members:
            name = member.filename
            if member.flag_bits & 1 or name.startswith("/") or set(name) & {"\\", ":"} or ".." in PurePosixPath(name).parts:
                raise OfficeError("office.invalid")
            lower = name.casefold()
            if any(piece in lower for piece in ("/embeddings/", "/activex/", "/externallinks/", "/vbaproject")) or lower == "xl/connections.xml":
                raise OfficeError("office.linked")
        types = fromstring(archive.read("[Content_Types].xml"))
        declared = [entry.get("ContentType") for entry in types.findall(f"{_TYPES}Override")
                    if entry.get("PartName") == "/" + part]
        if types.tag != f"{_TYPES}Types" or declared != [
            f"application/vnd.openxmlformats-officedocument.{content}.main+xml"
        ]:
            raise OfficeError("office.invalid")
        for name in sorted(names):
            if not name.endswith(".rels"):
                continue
            relationships = fromstring(archive.read(name))
            if relationships.tag != f"{_RELS}Relationships":
                raise OfficeError("office.invalid")
            main_parts = []
            for entry in relationships.findall(f"{_RELS}Relationship"):
                kind = entry.get("Type", "")
                target = unquote(entry.get("Target", ""))
                mode = entry.get("TargetMode", "Internal")
                if mode == "External":
                    if kind not in _HYPERLINK_TYPES or urlsplit(target).scheme not in {
                        "http", "https", "mailto",
                    }:
                        raise OfficeError("office.linked")
                elif mode != "Internal" or ":" in target or "\\" in target or target.startswith("//"):
                    raise OfficeError("office.linked")
                elif kind in _MAIN_TYPES:
                    main_parts.append(target.removeprefix("/"))
            if name == "_rels/.rels" and main_parts != [part]:
                raise OfficeError("office.invalid")


def _run(command: list[str], work: Path) -> None:
    environment = os.environ | {"SAL_DISABLE_PRINTERLIST": "1", "SAL_DISABLE_DEFAULTPRINTER": "1"}
    with subprocess.Popen(
        command, cwd=work, env=environment, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=os.name != "nt", **NO_WINDOW,
    ) as process:
        try:
            code = process.wait(timeout=TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired as error:
            if os.name == "nt":
                taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
                try:
                    subprocess.run(
                        [str(taskkill), "/PID", str(process.pid), "/T", "/F"], timeout=5,
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        **NO_WINDOW,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    pass
                finally:
                    process.kill()
            else:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            raise OfficeError("office.timeout") from error
    if code != 0:
        raise OfficeError("office.failed")


def convert(data: bytes, suffix: str) -> bytes:
    """Validate, export with a fresh profile, then verify the actual PDF."""
    if suffix not in FORMATS or not data:
        raise OfficeError("office.invalid")
    if len(data) > MAX_BYTES:
        raise OfficeError("office.limit")
    engine = engine_path()
    if engine is None:
        raise OfficeError("office.engine")
    if not _SLOTS.acquire(blocking=False):
        raise OfficeError("office.busy")
    try:
        try:
            _validate_package(data, suffix)
        except OfficeError:
            raise
        except (zipfile.BadZipFile, ParseError, DefusedXmlException, NotImplementedError, ValueError) as error:
            raise OfficeError("office.invalid") from error
        _, _, input_filter, pdf_filter = FORMATS[suffix]
        with tempfile.TemporaryDirectory(prefix="versocon-office-") as directory:
            work = Path(directory)
            source = work / f"document{suffix}"
            source.write_bytes(data)
            profile = work / "profile"
            (profile / "user").mkdir(parents=True)
            (profile / "user" / "registrymodifications.xcu").write_text(_PROFILE, encoding="utf-8")
            _run([
                str(engine), f"-env:UserInstallation={profile.as_uri()}", "--headless", "--norestore",
                f"--infilter={input_filter}", "--convert-to", f"pdf:{pdf_filter}", "--outdir", str(work), str(source),
            ], work)
            output = work / "document.pdf"
            if not output.is_file() or output.stat().st_size > MAX_OUTPUT_BYTES:
                raise OfficeError("office.failed")
            pdf_data = output.read_bytes()
            with pymupdf.open(stream=pdf_data, filetype="pdf") as pdf:
                if not pdf_data.startswith(b"%PDF-") or pdf.needs_pass or not len(pdf):
                    raise OfficeError("office.failed")
            return pdf_data
    except (OSError, pymupdf.FileDataError) as error:
        raise OfficeError("office.failed") from error
    finally:
        _SLOTS.release()
