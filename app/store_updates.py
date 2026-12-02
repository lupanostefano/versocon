"""Microsoft Store calls owned by VersoCon's native desktop window."""
from __future__ import annotations

from concurrent.futures import Future
from threading import Lock

_window = None
_install_lock = Lock()
_CHECK_TIMEOUT = 10.0


class StoreUpdateError(RuntimeError):
    """The native Store update service or window is unavailable."""


def bind_window(window) -> None:
    """Keep the WinForms window available to the loopback API."""
    global _window
    _window = window


def _dispatch(callback) -> None:
    from System import Action

    window = _window
    if window is None or window.IsDisposed or not window.IsHandleCreated:
        raise StoreUpdateError("VersoCon desktop window unavailable")
    window.BeginInvoke(Action(lambda: callback(window.Handle.ToInt64())))


def _store_operation(start, finish, timeout: float | None = None, cancelled=None):
    """Start WinRT on the owning UI thread and wait on the API worker."""
    result = Future()

    operation = None

    def on_ui_thread(hwnd: int) -> None:
        nonlocal operation
        if not result.set_running_or_notify_cancel():
            return
        try:
            from winrt.runtime import ApartmentType, init_apartment, uninit_apartment
            from winrt.runtime.interop import initialize_with_window
            from winrt.windows.foundation import AsyncStatus
            from winrt.windows.services.store import StoreContext

            def completed(sender, status):
                try:
                    value = cancelled if status == AsyncStatus.CANCELED and cancelled is not None else finish(sender.get_results())
                    result.set_result(value)
                except Exception as error:
                    result.set_exception(error)

            init_apartment(ApartmentType.SINGLE_THREADED)
            try:
                context = StoreContext.get_default()
                initialize_with_window(context, hwnd)
                operation = start(context)
                operation.completed = completed
            finally:
                uninit_apartment()
        except Exception as error:
            result.set_exception(error)

    try:
        _dispatch(on_ui_thread)
        return result.result(timeout=timeout)
    except Exception as error:
        result.cancel()
        raise StoreUpdateError("Microsoft Store update operation unavailable") from error


def _available_packages() -> tuple:
    return _store_operation(
        lambda context: context.get_app_and_optional_store_package_updates_async(),
        tuple,
        _CHECK_TIMEOUT,
    )


def has_update() -> bool:
    """Ask the Store whether it offers an update to this installed package."""
    return bool(_available_packages())


def install_update() -> str:
    """Ask Windows to confirm and install only packages offered by the Store."""
    if not _install_lock.acquire(blocking=False):
        return "busy"
    try:
        packages = _available_packages()
        if not packages:
            return "up_to_date"

        def finish(result) -> str:
            from winrt.windows.services.store import StorePackageUpdateState

            if result.overall_state == StorePackageUpdateState.COMPLETED:
                return "completed"
            if result.overall_state == StorePackageUpdateState.CANCELED:
                return "cancelled"
            raise StoreUpdateError(f"Microsoft Store update state: {result.overall_state}")

        return _store_operation(
            lambda context: context.request_download_and_install_store_package_updates_async(packages),
            finish,
            cancelled="cancelled",
        )
    finally:
        _install_lock.release()
