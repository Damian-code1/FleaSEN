"""Application boot: configuration, proxy, Roblox lifecycle, tray and window."""

from __future__ import annotations

import ctypes
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QMessageBox

from .config import ConfigManager
from .gui.dashboard import Dashboard
from .tray import TrayIcon
from .utils import (
    APP_NAME,
    APP_VERSION,
    CONFIG_DIR,
    PROFILES_DIR,
    delete_cache,
    get_icon_path,
    get_roblox_process_identity,
    is_roblox_running,
    log_buffer,
    terminate_roblox,
    wait_for_roblox_exit,
)
from .utils.windows import (
    arm_roblox_gdk_env_proxy,
    close_roblox_for_env_lifecycle,
    disarm_roblox_gdk_env_proxy,
    is_env_proxy_relaunched_player_running,
    relaunch_roblox_with_proxy_env,
    resolve_roblox_player_exe_for_launch,
    run_gdk_debugger_command_line,
)

if TYPE_CHECKING:
    from .proxy.master import ProxyMaster

__all__ = ['FleasenApp', 'main']

_GDK_DEBUGGER_SWITCH: Final = '--fleasen-gdk-debugger'
_MUTEX_NAME: Final = 'Local\\FleaSEN-single-instance'
_ERROR_ALREADY_EXISTS: Final = 183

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
    """Own every long-lived object and the Roblox launch watcher."""

    def __init__(self, app: QApplication) -> None:
        from .proxy.master import ProxyMaster

        self._app = app
        self.config = ConfigManager()
        self.config.reconcile_profiles()

        self._proxy: ProxyMaster = ProxyMaster(
            self.config,
            on_proxy_start_error=self._on_proxy_start_error,
        )
        self._lifecycle = self._build_lifecycle()
        self._roblox_was_running = is_roblox_running()
        self._launch_thread: threading.Thread | None = None
        self._quitting = False

        self.window = Dashboard(self.config, self._proxy.replacer, self)
        self.window.quit_requested.connect(self.quit)
        self.window.hidden_to_tray.connect(self._on_hidden_to_tray)

        self.tray = TrayIcon(self.window)
        self.tray.show_window_requested.connect(self.show_window)
        self.tray.page_requested.connect(self._show_page)
        self.tray.proxy_toggle_requested.connect(self._toggle_proxy_from_tray)
        self.tray.quit_requested.connect(self.quit)
        self.tray.show()

        self._watcher = QTimer(self._app)
        self._watcher.setInterval(1200)
        self._watcher.timeout.connect(self._poll_roblox)
        self._watcher.start()

        log_buffer.log('App', f'{APP_NAME} {APP_VERSION} started')
        if self.config.proxy_enabled:
            self.start_proxy()
        self.tray.set_proxy_running(self._proxy.is_running)

        if self.config.open_dashboard_on_launch or not self.config.first_run_complete:
            self.show_window()
        if not self.config.first_run_complete:
            self.config.first_run_complete = True

    # Roblox lifecycle

    def _build_lifecycle(self) -> Any:
        from .proxy.env_lifecycle import EnvProxyLifecycleController

        return EnvProxyLifecycleController(
            config_manager=self.config,
            proxy_master=self._proxy,
            resolve_player_exe=resolve_roblox_player_exe_for_launch,
            relaunch_player=self._relaunch_player,
            is_player_running=is_roblox_running,
            get_player_identity=get_roblox_process_identity,
            terminate_player=close_roblox_for_env_lifecycle,
            wait_for_player_exit=wait_for_roblox_exit,
            adopted_player=is_env_proxy_relaunched_player_running(),
        )

    def _prepare_launch(self, exe_path: Path) -> bool:
        """Verify the CA bundle and optionally drop the Roblox cache."""
        result = self._proxy.ensure_env_proxy_roblox_ca(Path(exe_path))
        if not result.get('success'):
            return False
        if self.config.clear_cache_on_launch:
            for message in delete_cache():
                log_buffer.log('Cache', message)
        return True

    def _relaunch_player(
        self,
        proxy_url: str,
        _launch_target: str | None,
        force: bool,
        cancel_event: threading.Event,
        _exe_path: Path | None,
        _player_already_stopped: bool,
    ) -> bool:
        """Adapt the lifecycle controller's call to the Windows relauncher."""
        return relaunch_roblox_with_proxy_env(
            proxy_url,
            force=force,
            cancel_event=cancel_event,
            prepare_launch=self._prepare_launch,
        )

    def _poll_roblox(self) -> None:
        running = is_roblox_running()
        was_running = self._roblox_was_running
        self._roblox_was_running = running
        self._proxy.set_roblox_player_running(running)

        if running and not was_running:
            self._on_roblox_started()
        elif was_running and not running and not self._lifecycle.consume_intentional_player_exit():
            self._lifecycle.note_unexpected_player_exit()

    def _on_roblox_started(self) -> None:
        if not self.config.proxy_enabled or not self.config.auto_relaunch_roblox:
            return
        if self._lifecycle.operation_in_progress:
            return
        if is_env_proxy_relaunched_player_running():
            log_buffer.log('Launcher', 'Roblox is already running behind the FleaSEN proxy')
            self._run_in_background(self._lifecycle.handle_adopted_player_launch)
            return
        log_buffer.log('Launcher', 'Roblox launch detected; converting it to the FleaSEN proxy')
        self._run_in_background(self._lifecycle.handle_player_launch)

    def _run_in_background(self, target: Any) -> None:
        if self._launch_thread is not None and self._launch_thread.is_alive():
            return
        thread = threading.Thread(target=target, name='fleasen-launch', daemon=True)
        self._launch_thread = thread
        thread.start()

    # Proxy control, as the window's controller

    @property
    def proxy_running(self) -> bool:
        """Whether the proxy worker is listening."""
        return self._proxy.is_running

    def start_proxy(self) -> None:
        """Start the proxy worker and arm Store/GDK activations."""
        if self._proxy.is_running:
            return
        self._proxy.start()
        if self._proxy.wait_for_env_proxy_ready(timeout=0.1):
            self._after_proxy_start()
        else:
            QTimer.singleShot(1500, self._after_proxy_start)
        self.tray.set_proxy_running(True)

    def _after_proxy_start(self) -> None:
        if not self._proxy.is_running:
            return
        arm_roblox_gdk_env_proxy(self._proxy.roblox_env_proxy_url())
        if self.config.show_notifications:
            self.tray.notify(APP_NAME, 'Proxy encendido. Abre Roblox normalmente.')
        self.tray.set_proxy_running(True)
        self.window.refresh_status()

    def stop_proxy(self) -> None:
        """Stop the proxy worker and restore normal Store activations."""
        if not self._proxy.is_running:
            return
        self._lifecycle.cancel()
        disarm_roblox_gdk_env_proxy()
        self._proxy.stop()
        self.tray.set_proxy_running(False)
        if self.config.show_notifications and not self._quitting:
            self.tray.notify(APP_NAME, 'Proxy apagado.')
        self.window.refresh_status()

    def restart_proxy(self) -> None:
        """Reload transport settings by cycling the worker."""
        if not self._proxy.is_running:
            return
        log_buffer.log('Proxy', 'Restarting the proxy to apply changed settings')
        self._proxy.stop()
        self._proxy.start()
        QTimer.singleShot(1500, self._after_proxy_start)

    def _on_proxy_start_error(self, code: str, details: dict) -> None:
        log_buffer.log('Proxy', f'Proxy error: {code}: {details}')
        if self.config.show_notifications:
            self.tray.notify(APP_NAME, f'Problema del proxy: {code}')

    # Window and tray

    def show_window(self) -> None:
        """Bring the window to the front."""
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def _show_page(self, index: int) -> None:
        self.window.show_page(index)
        self.show_window()

    def _on_hidden_to_tray(self) -> None:
        if self.config.show_notifications:
            self.tray.notify(APP_NAME, 'Sigue corriendo en la bandeja.')

    def _toggle_proxy_from_tray(self) -> None:
        if self._proxy.is_running:
            self.config.proxy_enabled = False
            self.stop_proxy()
        else:
            self.config.proxy_enabled = True
            self.start_proxy()
        self.window.settings_view.reload()
        self.window.refresh_status()

    # Shutdown

    def quit(self) -> None:
        """Shut everything down in order and leave the event loop."""
        if self._quitting:
            return
        self._quitting = True
        self._watcher.stop()
        self.window.shutdown()
        self.config.save()

        self._lifecycle.cancel()
        disarm_roblox_gdk_env_proxy()

        if self.config.close_roblox_on_exit and is_roblox_running():
            log_buffer.log('App', 'Closing Roblox before exit')
            if not close_roblox_for_env_lifecycle():
                terminate_roblox()
            wait_for_roblox_exit(10.0)

        if self._proxy.is_running:
            self._proxy.stop()

        if self.config.auto_delete_cache_on_exit:
            for message in delete_cache():
                log_buffer.log('Cache', message)

        log_buffer.log('App', f'{APP_NAME} stopped')
        self.tray.hide()
        self._app.quit()


def main() -> int:
    """Run FleaSEN; return the process exit code."""
    if _GDK_DEBUGGER_SWITCH in sys.argv[1:]:
        return run_gdk_debugger_command_line(sys.argv[1:])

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
