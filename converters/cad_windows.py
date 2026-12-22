"""Launch the native DWG tools in a Windows AppContainer without capabilities."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

_DLLS = ("libredwg-0.dll", "libiconv-2.dll", "libpcre2-8-0.dll", "libpcre2-16-0.dll")
_MAX_BINARY = 48 * 1024 * 1024
_ENV_KEYS = ("APPDATA", "LOCALAPPDATA", "SystemDrive", "SystemRoot", "USERPROFILE", "WINDIR")

# The tools print nothing we read. A console would add one more process each, and the job allows only two.
_DETACHED = 0x00000008
_NOT_ENOUGH_QUOTA = 1816
_SLOT_WAIT = 5

_PTR = ctypes.c_void_p
_DWORD = wintypes.DWORD


class _SecurityCapabilities(ctypes.Structure):
    _fields_ = [("sid", _PTR), ("capabilities", _PTR), ("count", _DWORD), ("reserved", _DWORD)]


class _StartupInfo(ctypes.Structure):
    _fields_ = [("size", _DWORD), ("reserved", _PTR), ("desktop", _PTR), ("title", _PTR),
                ("coordinates_and_flags", _DWORD * 8), ("reserved_count", wintypes.WORD),
                ("reserved_bytes", _PTR), ("stdin", wintypes.HANDLE), ("stdout", wintypes.HANDLE),
                ("stderr", wintypes.HANDLE)]


class _StartupInfoEx(ctypes.Structure):
    _fields_ = [("startup", _StartupInfo), ("attributes", _PTR)]


class _ProcessInfo(ctypes.Structure):
    _fields_ = [("process", wintypes.HANDLE), ("thread", wintypes.HANDLE), ("pid", _DWORD), ("tid", _DWORD)]


def _api(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.argtypes, function.restype = arguments, result
    return function


def _checked(success):
    if not success:
        raise ctypes.WinError(ctypes.get_last_error())


def _when_slot_is_free(start):
    """Windows counts a finished process in the job until it is torn down: wait for its place."""
    deadline = time.monotonic() + _SLOT_WAIT
    while True:
        try:
            return start()
        except OSError as error:
            if getattr(error, "winerror", None) != _NOT_ENOUGH_QUOTA or time.monotonic() >= deadline:
                raise
        time.sleep(.02)


def _stage_engine(engine: Path, destination: Path) -> Path:
    """Make only the two tools and their known runtime DLLs accessible to the decoder."""
    for name in (engine.name, "dwgread.exe", *_DLLS):
        source = engine.with_name(name)
        if name in _DLLS and not source.exists():
            continue
        if source.resolve(strict=True).parent != engine.parent or not source.is_file():
            raise OSError("Invalid decoder binary")
        with source.open("rb") as binary:
            data = binary.read(_MAX_BINARY + 1)
        if not data or len(data) > _MAX_BINARY:
            raise OSError("Invalid decoder binary size")
        (destination / name).write_bytes(data)
    return destination / engine.name


@contextmanager
def decoder_sandbox(engine: Path, files: Path):
    """Stage input and tools separately, and remove the per-conversion container on exit."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    userenv = ctypes.WinDLL("userenv", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    profile = _api(userenv, "CreateAppContainerProfile", ctypes.c_long, wintypes.LPCWSTR,
                   wintypes.LPCWSTR, wintypes.LPCWSTR, _PTR, _DWORD, ctypes.POINTER(_PTR))
    remove_profile = _api(userenv, "DeleteAppContainerProfile", ctypes.c_long, wintypes.LPCWSTR)
    free_sid = _api(advapi, "FreeSid", _PTR, _PTR)
    sid_string = _api(advapi, "ConvertSidToStringSidW", wintypes.BOOL, _PTR, ctypes.POINTER(wintypes.LPWSTR))
    local_free = _api(kernel, "LocalFree", _PTR, _PTR)
    initialize = _api(kernel, "InitializeProcThreadAttributeList", wintypes.BOOL, _PTR, _DWORD,
                      _DWORD, ctypes.POINTER(ctypes.c_size_t))
    update = _api(kernel, "UpdateProcThreadAttribute", wintypes.BOOL, _PTR, _DWORD, ctypes.c_size_t,
                  _PTR, ctypes.c_size_t, _PTR, _PTR)
    delete = _api(kernel, "DeleteProcThreadAttributeList", None, _PTR)

    tools = files.with_name("decoder")
    tools.mkdir()
    executable = _stage_engine(engine, tools)
    with ExitStack() as cleanup:
        name = "VersoCon.Cad." + uuid4().hex
        sid = _PTR()
        if profile(name, "VersoCon DWG", "Restricted drawing decoder", None, 0, ctypes.byref(sid)):
            raise OSError("Cannot create the decoder AppContainer")
        cleanup.callback(remove_profile, name)
        cleanup.callback(free_sid, sid)
        string = wintypes.LPWSTR()
        _checked(sid_string(sid, ctypes.byref(string)))
        cleanup.callback(local_free, ctypes.cast(string, _PTR))
        icacls = str(Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe")
        package_sid = "*" + string.value
        # Allow creation of files, with no permission to alter the directory or create subdirectories.
        for folder, options in (
            (tools, ["/grant:r", f"{package_sid}:(OI)(CI)RX"]),
            (files, ["/grant:r", f"{package_sid}:(OI)(IO)M", "/setintegritylevel", "(OI)(CI)L"]),
            (files, ["/grant", f"{package_sid}:(RD,WD,REA,X,RA,RC,S)"]),
        ):
            try:
                _when_slot_is_free(lambda: subprocess.run(
                    [icacls, str(folder), *options, "/Q"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, check=True, timeout=5, creationflags=_DETACHED))
            except subprocess.SubprocessError as error:
                raise OSError("Cannot restrict decoder workspace") from error
        attributes_size = ctypes.c_size_t()
        initialize(None, 1, 0, ctypes.byref(attributes_size))
        if not attributes_size.value:
            raise ctypes.WinError(ctypes.get_last_error())
        attributes = ctypes.create_string_buffer(attributes_size.value)
        _checked(initialize(attributes, 1, 0, ctypes.byref(attributes_size)))
        cleanup.callback(delete, attributes)
        capabilities = _SecurityCapabilities(sid, None, 0, 0)
        # PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES
        _checked(update(attributes, 0, 0x20009, ctypes.byref(capabilities), ctypes.sizeof(capabilities), None, None))
        yield executable, lambda command: _launch(kernel, attributes, command, files)


@contextmanager
def _launch(kernel, attributes, command, files):
    """Yield a status callable and close or terminate the native child on exit."""
    create = _api(kernel, "CreateProcessW", wintypes.BOOL, wintypes.LPCWSTR, wintypes.LPWSTR,
                  _PTR, _PTR, wintypes.BOOL, _DWORD, _PTR, wintypes.LPCWSTR, _PTR, _PTR)
    close = _api(kernel, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
    wait = _api(kernel, "WaitForSingleObject", _DWORD, wintypes.HANDLE, _DWORD)
    exit_code = _api(kernel, "GetExitCodeProcess", wintypes.BOOL, wintypes.HANDLE, ctypes.POINTER(_DWORD))
    terminate = _api(kernel, "TerminateProcess", wintypes.BOOL, wintypes.HANDLE, wintypes.UINT)

    args = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
    environment = {key: os.environ[key] for key in _ENV_KEYS if key in os.environ}
    environment.update(TMP=str(files), TEMP=str(files))
    block = ctypes.create_unicode_buffer("\0".join(f"{key}={environment[key]}"
                                                    for key in sorted(environment, key=str.casefold)) + "\0")
    startup = _StartupInfoEx()
    startup.startup.size = ctypes.sizeof(startup)
    startup.attributes = ctypes.cast(attributes, _PTR)
    child = _ProcessInfo()
    # EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT
    _when_slot_is_free(lambda: _checked(create(command[0], args, None, None, False, 0x00080400 | _DETACHED,
                                               block, str(files), ctypes.byref(startup), ctypes.byref(child))))
    close(child.thread)

    def poll():
        result = wait(child.process, 0)
        if result == 258:  # WAIT_TIMEOUT
            return None
        _checked(result == 0)
        status = _DWORD()
        _checked(exit_code(child.process, ctypes.byref(status)))
        return status.value

    try:
        yield poll
    finally:
        try:
            if wait(child.process, 0) == 258:
                terminate(child.process, 1)
                wait(child.process, 1000)
        finally:
            close(child.process)
