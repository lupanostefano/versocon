"""Export Office documents to PDF with a local LibreOffice engine.

Nothing outside the document is ever loaded. In OOXML packages every link to an
external resource is neutralised before the engine starts; for all formats the
engine profile disables macros, active content and link updates, and routes any
network access to a closed local port.
"""
from __future__ import annotations

import atexit
import io
import os
import shutil
import signal
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from threading import BoundedSemaphore, Lock, Thread
from urllib.parse import unquote, urlsplit
from xml.etree.ElementTree import ParseError, register_namespace, tostring

import pymupdf
from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from converters.engines import frozen_engine_path
from converters.proc import NO_WINDOW

MAX_BYTES = 100 * 1024 * 1024
MAX_EXPANDED_BYTES = 512 * 1024 * 1024
MAX_XML_BYTES = 128 * 1024 * 1024
MAX_MEMBERS = 10_000
MAX_OUTPUT_BYTES = 300 * 1024 * 1024
TIMEOUT_SECONDS = 240
# OOXML: suffix -> (main part, content type, import filter, export filter)
FORMATS = {
    ".docx": ("word/document.xml", "wordprocessingml.document", "Office Open XML Text", "writer_pdf_Export"),
    ".xlsx": ("xl/workbook.xml", "spreadsheetml.sheet", "Calc Office Open XML", "calc_pdf_Export"),
    ".pptx": ("ppt/presentation.xml", "presentationml.presentation", "Impress Office Open XML", "impress_pdf_Export"),
}
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# Other formats: suffix -> (first bytes, import filter, export filter)
OTHER_FORMATS = {
    ".doc": (_OLE, "MS Word 97", "writer_pdf_Export"),
    ".xls": (_OLE, "MS Excel 97", "calc_pdf_Export"),
    ".ppt": (_OLE, "MS PowerPoint 97", "impress_pdf_Export"),
    ".rtf": (b"{\\rtf", "Rich Text Format", "writer_pdf_Export"),
    ".odt": (b"PK", "writer8", "writer_pdf_Export"),
    ".ods": (b"PK", "calc8", "calc_pdf_Export"),
    ".odp": (b"PK", "impress8", "impress_pdf_Export"),
}
_ODF_TYPES = {".odt": b"application/vnd.oasis.opendocument.text",
              ".ods": b"application/vnd.oasis.opendocument.spreadsheet",
              ".odp": b"application/vnd.oasis.opendocument.presentation"}
_SLOTS = BoundedSemaphore(2)
_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_RELS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_OFFICE_RELS = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/",
    "http://purl.oclc.org/ooxml/officeDocument/relationships/",
)
_HYPERLINK_TYPES = {prefix + "hyperlink" for prefix in _OFFICE_RELS}
_MAIN_TYPES = {prefix + "officeDocument" for prefix in _OFFICE_RELS}
_NOWHERE = "about:blank"
register_namespace("", _RELS.strip("{}"))  # LibreOffice refuses prefixed relationship parts
_PROFILE = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
  <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
    <prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop>
    <prop oor:name="DisableActiveContent" oor:op="fuse"><value>true</value></prop>
    <prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop>
    <prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Writer/Content/Update">
    <prop oor:name="Link" oor:op="fuse"><value>0</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Calc/Content/Update">
    <prop oor:name="Link" oor:op="fuse"><value>2</value></prop>
  </item>
  <item oor:path="/org.openoffice.Inet/Settings">
    <prop oor:name="ooInetProxyType" oor:op="fuse"><value>2</value></prop>
    <prop oor:name="ooInetHTTPProxyName" oor:op="fuse"><value>127.0.0.1</value></prop>
    <prop oor:name="ooInetHTTPProxyPort" oor:op="fuse"><value>9</value></prop>
    <prop oor:name="ooInetHTTPSProxyName" oor:op="fuse"><value>127.0.0.1</value></prop>
    <prop oor:name="ooInetHTTPSProxyPort" oor:op="fuse"><value>9</value></prop>
    <prop oor:name="ooInetNoProxy" oor:op="fuse"><value></value></prop>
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


def is_supported(suffix: str) -> bool:
    return suffix in FORMATS or suffix in OTHER_FORMATS


def _check_archive(archive: zipfile.ZipFile) -> set[str]:
    """Names in the package, after refusing bombs, duplicates and unsafe paths."""
    members = archive.infolist()
    if len(members) > MAX_MEMBERS or sum(member.file_size for member in members) > MAX_EXPANDED_BYTES:
        raise OfficeError("office.limit")
    names = {member.filename for member in members}
    if len({name.casefold() for name in names}) != len(members):
        raise OfficeError("office.invalid")
    for member in members:
        name = member.filename
        if member.flag_bits & 1:
            raise OfficeError("office.locked")
        if name.startswith("/") or set(name) & {"\\", ":"} or ".." in PurePosixPath(name).parts:
            raise OfficeError("office.invalid")
        if name.endswith((".xml", ".rels")) and member.file_size > MAX_XML_BYTES:
            raise OfficeError("office.limit")
    return names


def _is_plain_link(target: str) -> bool:
    """A hyperlink the reader may click: web, mail, phone or a place in the document."""
    return target.startswith("#") or urlsplit(target).scheme in {"http", "https", "mailto", "tel"}


def _clean_relationships(raw: bytes) -> tuple[bytes, int, list[str]]:
    """(xml, resources detached, main parts) of a .rels part.

    External resources (linked pictures, templates, workbooks) point to nothing;
    the document keeps the copy it carries, if any.
    """
    root = fromstring(raw)
    if root.tag != f"{_RELS}Relationships":
        raise OfficeError("office.invalid")
    detached, changed, main_parts = 0, False, []
    for entry in root.findall(f"{_RELS}Relationship"):
        kind, target = entry.get("Type", ""), unquote(entry.get("Target", ""))
        if entry.get("TargetMode", "Internal") == "External":
            if kind in _HYPERLINK_TYPES and _is_plain_link(target):
                continue
            entry.set("Target", _NOWHERE)
            changed = True
            detached += not kind.endswith(("/hyperlink", "/attachedTemplate"))
        elif ":" in target or "\\" in target or target.startswith("//"):
            raise OfficeError("office.linked")
        elif kind in _MAIN_TYPES:
            main_parts.append(target.removeprefix("/"))
    if not changed:
        return raw, 0, main_parts
    return tostring(root, encoding="UTF-8", xml_declaration=True), detached, main_parts


def _safe_package(data: bytes, suffix: str) -> tuple[bytes, int]:
    """Validate an OOXML package and return it without external resources."""
    part, content, _, _ = FORMATS[suffix]
    if data.startswith(_OLE):
        raise OfficeError("office.locked")  # a password-protected OOXML file is an OLE container
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = _check_archive(archive)
        if not {part, "[Content_Types].xml", "_rels/.rels"} <= names:
            raise OfficeError("office.invalid")
        if any("/vbaproject" in name.casefold() or "/activex/" in name.casefold() for name in names):
            raise OfficeError("office.linked")
        types = fromstring(archive.read("[Content_Types].xml"))
        declared = [entry.get("ContentType") for entry in types.findall(f"{_TYPES}Override")
                    if entry.get("PartName") == "/" + part]
        if types.tag != f"{_TYPES}Types" or declared != [
            f"application/vnd.openxmlformats-officedocument.{content}.main+xml"
        ]:
            raise OfficeError("office.invalid")
        replaced: dict[str, bytes] = {}
        total = 0
        for name in sorted(name for name in names if name.endswith(".rels")):
            raw = archive.read(name)
            clean, detached, main_parts = _clean_relationships(raw)
            if name == "_rels/.rels" and main_parts != [part]:
                raise OfficeError("office.invalid")
            total += detached
            if clean is not raw:
                replaced[name] = clean
        if not replaced:
            return data, 0
        with zipfile.ZipFile(output := io.BytesIO(), "w", zipfile.ZIP_DEFLATED, compresslevel=1) as safe:
            for member in archive.infolist():
                if not member.is_dir():
                    safe.writestr(member.filename, replaced.get(member.filename) or archive.read(member))
        return output.getvalue(), total


def _check_other(data: bytes, suffix: str) -> None:
    if not data.startswith(OTHER_FORMATS[suffix][0]):
        raise OfficeError("office.invalid")
    if suffix in _ODF_TYPES:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = _check_archive(archive)
            if "mimetype" not in names or archive.read("mimetype").strip() != _ODF_TYPES[suffix]:
                raise OfficeError("office.invalid")
            if b"encryption-data" in archive.read("META-INF/manifest.xml"):
                raise OfficeError("office.locked")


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


def _new_profile(profile: Path) -> None:
    (profile / "user").mkdir(parents=True)
    (profile / "user" / "registrymodifications.xcu").write_text(_PROFILE, encoding="utf-8")


def _export(engine: Path, source: Path, profile: Path, input_filter: str, pdf_filter: str) -> None:
    _run([
        str(engine), f"-env:UserInstallation={profile.as_uri()}", "--headless", "--norestore",
        f"--infilter={input_filter}", "--convert-to", f"pdf:{pdf_filter}",
        "--outdir", str(source.parent), str(source),
    ], source.parent)


class _WarmProfile:
    """A profile already initialised by the engine: later conversions take half the time.

    It is built by converting a text of ours, never a user document, and every
    conversion works on its own copy, so documents cannot influence each other.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._path: Path | None = None
        self._started = False

    def copy_to(self, profile: Path) -> None:
        if self._path is None:
            _new_profile(profile)
            return
        shutil.copytree(self._path, profile)
        (profile / "user" / "registrymodifications.xcu").write_text(_PROFILE, encoding="utf-8")

    def prepare(self, engine: Path) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
        Thread(target=self._build, args=(engine,), daemon=True).start()

    def _build(self, engine: Path) -> None:
        work = Path(tempfile.mkdtemp(prefix="versocon-office-"))
        atexit.register(shutil.rmtree, work, ignore_errors=True)
        try:
            source = work / "warm.rtf"
            source.write_bytes(rb"{\rtf1 VersoCon\par}")
            _new_profile(work / "profile")
            _export(engine, source, work / "profile", "Rich Text Format", "writer_pdf_Export")
            self._path = work / "profile"
        except (OSError, OfficeError):
            pass  # only slower: each conversion then starts from a new profile


_WARM = _WarmProfile()


def convert(data: bytes, suffix: str) -> tuple[bytes, int]:
    """Return ``(pdf, detached)``: the PDF and how many external resources were left out."""
    if not is_supported(suffix) or not data:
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
            detached = 0
            if suffix in FORMATS:
                data, detached = _safe_package(data, suffix)
            else:
                _check_other(data, suffix)
        except OfficeError:
            raise
        except (zipfile.BadZipFile, ParseError, DefusedXmlException, NotImplementedError, KeyError, ValueError) as error:
            raise OfficeError("office.invalid") from error
        input_filter, pdf_filter = (FORMATS.get(suffix) or OTHER_FORMATS[suffix])[-2:]
        with tempfile.TemporaryDirectory(prefix="versocon-office-") as directory:
            work = Path(directory)
            source = work / f"document{suffix}"
            source.write_bytes(data)
            profile = work / "profile"
            _WARM.copy_to(profile)
            _export(engine, source, profile, input_filter, pdf_filter)
            output = work / "document.pdf"
            if not output.is_file() or output.stat().st_size > MAX_OUTPUT_BYTES:
                raise OfficeError("office.failed")
            pdf_data = output.read_bytes()
            with pymupdf.open(stream=pdf_data, filetype="pdf") as pdf:
                if not pdf_data.startswith(b"%PDF-") or pdf.needs_pass or not len(pdf):
                    raise OfficeError("office.failed")
            _WARM.prepare(engine)
            return pdf_data, detached
    except (OSError, pymupdf.FileDataError) as error:
        raise OfficeError("office.failed") from error
    finally:
        _SLOTS.release()
