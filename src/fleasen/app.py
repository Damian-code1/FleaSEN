"""Application boot: configuration, window, tray and the Roblox watcher."""

from __future__ import annotations

import ctypes
import sys
from typing import Any, Final

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QMessageBox

from .cache import swap_activity
from .config import ConfigManager
from .gui.dashboard import Dashboard
from .tray import TrayIcon
from .utils import (
    APP_NAME,
    APP_VERSION,
    CONFIG_DIR,
    PROFILES_DIR,
    close_roblox_gracefully,
    get_icon_path,
    is_roblox_running,
    log_buffer,
    terminate_roblox,
    wait_for_roblox_exit,
)

__all__ = ['FleasenApp', 'main']

_MUTEX_NAME: Final = 'Local\\FleaSEN-single-instance'
_ERROR_ALREADY_EXISTS: Final = 183
_ROBLOX_POLL_MS: Final = 1200
_ROBLOX_EXIT_TIMEOUT: Final = 10.0

_instance_mutex: Any = None


def _acquire_single_instance() -> bool:
    """Claim the single-instance mutex; return whether this process won it."""
    global _instance_mutex  # noqa: PLW0603 - the handle must outlive this call

    if sys.platform != 'win32':
        return True
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, True, _MUTEX_NAME)
    if not handle:
        return True
    if kernel32.GetLastError() == _ERROR_ALREADY_EXISTS:
        return False
    _instance_mutex = handle
    return True


class FleasenApp:
    """Own every long-lived object and watch for Roblox opening and closing."""

    def __init__(self, app: QApplication) -> None:
        self._app = app
        self.config = ConfigManager()
        self.config.reconcile_profiles()

        self._roblox_was_running = is_roblox_running()
        self._quitting = False

        self.window = Dashboard(self.config, swap_activity)
        self.window.quit_requested.connect(self.quit)
        self.window.hidden_to_tray.connect(self._on_hidden_to_tray)

        self.tray = TrayIcon(self.window)
        self.tray.show_window_requested.connect(self.show_window)
        self.tray.page_requested.connect(self._show_page)
        self.tray.apply_requested.connect(self._apply_from_tray)
        self.tray.quit_requested.connect(self.quit)
        self.tray.show()

        self._watcher = QTimer(self._app)
        self._watcher.setInterval(_ROBLOX_POLL_MS)
        self._watcher.timeout.connect(self._poll_roblox)
        self._watcher.start()

        log_buffer.log('App', f'{APP_NAME} {APP_VERSION} started')

        if self.config.open_dashboard_on_launch or not self.config.first_run_complete:
            self.show_window()
        if not self.config.first_run_complete:
            self.config.first_run_complete = True

    # Roblox watcher

    def _poll_roblox(self) -> None:
        """Keep the window's status in step with the Roblox client."""
        running = is_roblox_running()
        if running == self._roblox_was_running:
            return
        self._roblox_was_running = running
        log_buffer.log('Roblox', 'Client opened' if running else 'Client closed')
        self.window.refresh_status()
        if not running and self.config.show_notifications:
            self.tray.notify(APP_NAME, 'Roblox cerrado: ya se pueden aplicar los reemplazos.')

    # Window and tray

    def show_window(self) -> None:
        """Bring the window to the front."""
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def _show_page(self, index: int) -> None:
        self.window.show_page(index)
        self.show_window()

    def _apply_from_tray(self) -> None:
        self.show_window()
        self.window.apply_now()

    def _on_hidden_to_tray(self) -> None:
        if self.config.show_notifications:
            self.tray.notify(APP_NAME, 'Sigue corriendo en la bandeja.')

    # Shutdown

    def quit(self) -> None:
        """Shut everything down in order and leave the event loop."""
        if self._quitting:
            return
        self._quitting = True
        self._watcher.stop()
        self.window.shutdown()
        self.config.save()

        if self.config.close_roblox_on_exit and is_roblox_running():
            log_buffer.log('App', 'Closing Roblox before exit')
            if not close_roblox_gracefully():
                terminate_roblox()
            wait_for_roblox_exit(_ROBLOX_EXIT_TIMEOUT)

        log_buffer.log('App', f'{APP_NAME} stopped')
        self.tray.hide()
        self._app.quit()


def main() -> int:
    """Run FleaSEN; return the process exit code."""
    if sys.platform != 'win32':
        sys.stderr.write('FleaSEN supports Windows only.\n')
        return 1

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setOrganizationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)
    icon_path = get_icon_path()
    if icon_path is not None:
        app.setWindowIcon(QIcon(str(icon_path)))

    if not _acquire_single_instance():
        QMessageBox.information(
            None,
            APP_NAME,
            f'{APP_NAME} ya está abierto. Búscalo en la bandeja del sistema.',
        )
        return 0

    fleasen = FleasenApp(app)
    app.aboutToQuit.connect(fleasen.quit)
    return app.exec()
