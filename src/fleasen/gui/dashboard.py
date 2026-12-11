"""The main window: navigation rail, pages and the proxy switch."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Protocol

from PyQt6.QtCore import QRect, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor, QIcon
from PyQt6.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..utils import APP_NAME, APP_TAGLINE, get_icon_path, is_roblox_running
from .about_view import AboutView
from .activity_view import ActivityView
from .glass import GlassWindow, StatusPill, TitleBar, muted
from .replacer_view import ReplacerView
from .settings_view import SettingsView
from .theme import build_stylesheet, glass_tint

if TYPE_CHECKING:
    from PyQt6.QtGui import QCloseEvent

    from ..config import ConfigManager
    from ..proxy.replacer import AssetReplacer

__all__ = ['Dashboard', 'ProxyController']

_MIN_SIZE: Final = (980, 660)


class ProxyController(Protocol):
    """What the window needs from whoever owns the proxy."""

    @property
    def proxy_running(self) -> bool:
        """Whether the proxy worker is listening."""
        ...

    def start_proxy(self) -> None:
        """Start the proxy worker."""
        ...

    def stop_proxy(self) -> None:
        """Stop the proxy worker."""
        ...

    def restart_proxy(self) -> None:
        """Apply changed transport settings to a running proxy."""
        ...


class Dashboard(GlassWindow):
    """The FleaSEN window."""

    quit_requested = pyqtSignal()
    hidden_to_tray = pyqtSignal()

    def __init__(
        self,
        config: ConfigManager,
        replacer: AssetReplacer,
        controller: ProxyController,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            tint=glass_tint(config.glass_opacity),
            blur=config.glass_blur,
            parent=parent,
        )
        self._config = config
        self._replacer = replacer
        self._controller = controller
        self._force_quit = False

        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(*_MIN_SIZE)
        icon_path = get_icon_path()
        self._icon = QIcon(str(icon_path)) if icon_path is not None else QIcon()
        if not self._icon.isNull():
            self.setWindowIcon(self._icon)

        self._build_chrome()
        self._build_pages()
        self.apply_theme()
        self._restore_geometry()

        self._status_timer = QTimer(self)
        self._status_timer.setInterval(1500)
        self._status_timer.timeout.connect(self.refresh_status)
        self._status_timer.start()
        self.refresh_status()

    # Construction

    def _build_chrome(self) -> None:
        self._title_bar = TitleBar(
            APP_NAME,
            icon=None if self._icon.isNull() else self._icon,
            hint=APP_TAGLINE,
            parent=self.frame,
        )
        self._title_bar.minimize_requested.connect(self.showMinimized)
        self._title_bar.maximize_requested.connect(self.toggle_maximized)
        self._title_bar.close_requested.connect(self.close)

        self._status = StatusPill()
        self._title_bar.add_widget(self._status)

        self._power_button = QPushButton('Encender')
        self._power_button.setObjectName('Primary')
        self._power_button.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._power_button.setToolTip('Enciende o apaga la interceptación')
        self._power_button.clicked.connect(self._toggle_proxy)
        self._title_bar.add_widget(self._power_button)

        self.content.addWidget(self._title_bar)

        split = QHBoxLayout()
        split.setContentsMargins(0, 0, 0, 0)
        split.setSpacing(0)
        self.content.addLayout(split, 1)

        self._sidebar = QWidget()
        self._sidebar.setObjectName('Sidebar')
        self._sidebar.setFixedWidth(196)
        sidebar_layout = QVBoxLayout(self._sidebar)
        sidebar_layout.setContentsMargins(12, 10, 12, 14)
        sidebar_layout.setSpacing(6)
        split.addWidget(self._sidebar)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._nav_buttons: list[QPushButton] = []
        for index, text in enumerate(
            ('Reemplazos', 'Actividad', 'Ajustes', 'Acerca de'),
        ):
            button = QPushButton(text)
            button.setObjectName('NavButton')
            button.setCheckable(True)
            button.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            button.clicked.connect(lambda _=False, page=index: self.show_page(page))
            self._nav_group.addButton(button, index)
            sidebar_layout.addWidget(button)
            self._nav_buttons.append(button)

        sidebar_layout.addStretch(1)
        self._roblox_hint = muted('Roblox: cerrado')
        sidebar_layout.addWidget(self._roblox_hint)

        page_host = QWidget()
        page_layout = QVBoxLayout(page_host)
        page_layout.setContentsMargins(18, 14, 18, 18)
        page_layout.setSpacing(0)
        split.addWidget(page_host, 1)

        self._pages = QStackedWidget()
        page_layout.addWidget(self._pages)

    def _build_pages(self) -> None:
        self.replacer_view = ReplacerView(self._config)
        self.activity_view = ActivityView(self._replacer, self._config)
        self.settings_view = SettingsView(self._config)
        self.about_view = AboutView()

        for page in (
            self.replacer_view,
            self.activity_view,
            self.settings_view,
            self.about_view,
        ):
            self._pages.addWidget(page)

        self.replacer_view.rules_changed.connect(self.activity_view.refresh)
        self.settings_view.appearance_changed.connect(self.apply_theme)
        self.settings_view.proxy_restart_needed.connect(self._apply_proxy_settings)

        self._nav_buttons[0].setChecked(True)
        self._pages.setCurrentIndex(0)

    # Appearance

    def apply_theme(self) -> None:
        """Rebuild the stylesheet and the window backdrop from the settings."""
        self.setStyleSheet(build_stylesheet(self._config.accent, self._config.glass_opacity))
        self.refresh_glass(glass_tint(self._config.glass_opacity), blur=self._config.glass_blur)
        self.backdrop.configure(
            picture=self._config.background_picture,
            snow=self._config.snow_enabled and not self._config.reduce_motion,
            dim=self._config.background_dim,
        )
        self.update()

    def show_page(self, index: int) -> None:
        """Switch to the page at *index* and sync the navigation rail."""
        index = max(0, min(self._pages.count() - 1, index))
        self._pages.setCurrentIndex(index)
        self._nav_buttons[index].setChecked(True)

    # Proxy

    def _toggle_proxy(self) -> None:
        if self._controller.proxy_running:
            self._config.proxy_enabled = False
            self._controller.stop_proxy()
        else:
            self._config.proxy_enabled = True
            self._controller.start_proxy()
        self.settings_view.reload()
        self.refresh_status()

    def _apply_proxy_settings(self) -> None:
        if self._config.proxy_enabled and not self._controller.proxy_running:
            self._controller.start_proxy()
        elif not self._config.proxy_enabled and self._controller.proxy_running:
            self._controller.stop_proxy()
        elif self._controller.proxy_running:
            self._controller.restart_proxy()
        self.refresh_status()

    def refresh_status(self) -> None:
        """Update the status pill, the power button and the Roblox hint."""
        running = self._controller.proxy_running
        if running:
            self._status.set_state('on', 'Interceptando')
            self._power_button.setText('Apagar')
            self._power_button.setObjectName('Danger')
        else:
            self._status.set_state('off', 'Apagado')
            self._power_button.setText('Encender')
            self._power_button.setObjectName('Primary')
        style = self._power_button.style()
        if style is not None:
            style.unpolish(self._power_button)
            style.polish(self._power_button)

        roblox = is_roblox_running()
        self._roblox_hint.setText('Roblox: abierto' if roblox else 'Roblox: cerrado')

    # Geometry and lifetime

    def _restore_geometry(self) -> None:
        stored = self._config.window_geometry
        parts = stored.split(',') if stored else []
        if len(parts) != 4:
            self.resize(*_MIN_SIZE)
            return
        try:
            x, y, width, height = (int(part) for part in parts)
        except ValueError:
            self.resize(*_MIN_SIZE)
            return
        width = max(width, _MIN_SIZE[0])
        height = max(height, _MIN_SIZE[1])
        self.setGeometry(QRect(x, y, width, height))

    def _store_geometry(self) -> None:
        if self.isMaximized() or self.isMinimized():
            return
        rect = self.geometry()
        self._config.window_geometry = f'{rect.x()},{rect.y()},{rect.width()},{rect.height()}'

    def request_quit(self) -> None:
        """Close the window for good, bypassing the tray behaviour."""
        self._force_quit = True
        self.close()

    def shutdown(self) -> None:
        """Release timers and listeners before the process exits."""
        self._status_timer.stop()
        self.activity_view.shutdown()
        self._store_geometry()

    def closeEvent(self, a0: QCloseEvent | None) -> None:  # noqa: N802 - Qt override
        self._store_geometry()
        if self._force_quit or not self._config.close_to_tray:
            if a0 is not None:
                a0.accept()
            self.quit_requested.emit()
            return
        if a0 is not None:
            a0.ignore()
        self.hide()
        self.hidden_to_tray.emit()
