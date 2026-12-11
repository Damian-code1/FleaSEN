"""The system tray icon and its menu."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtWidgets import QMenu, QSystemTrayIcon

from .utils import APP_NAME, APP_TAGLINE, get_icon_path

if TYPE_CHECKING:
    from PyQt6.QtWidgets import QWidget

__all__ = ['TrayIcon']


class TrayIcon(QSystemTrayIcon):
    """A small menu that mirrors the window's main actions."""

    show_window_requested = pyqtSignal()
    page_requested = pyqtSignal(int)
    apply_requested = pyqtSignal()
    quit_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        icon_path = get_icon_path()
        super().__init__(QIcon(str(icon_path)) if icon_path is not None else QIcon(), parent)
        self.setToolTip(f'{APP_NAME} — {APP_TAGLINE}')

        menu = QMenu()

        open_action = QAction(f'Abrir {APP_NAME}', menu)
        open_action.triggered.connect(self.show_window_requested.emit)
        menu.addAction(open_action)

        menu.addSeparator()

        rules_action = QAction('Reemplazos', menu)
        rules_action.triggered.connect(lambda: self.page_requested.emit(0))
        menu.addAction(rules_action)

        activity_action = QAction('Actividad', menu)
        activity_action.triggered.connect(lambda: self.page_requested.emit(1))
        menu.addAction(activity_action)

        settings_action = QAction('Ajustes', menu)
        settings_action.triggered.connect(lambda: self.page_requested.emit(2))
        menu.addAction(settings_action)

        menu.addSeparator()

        apply_action = QAction('Aplicar reemplazos', menu)
        apply_action.triggered.connect(self.apply_requested.emit)
        menu.addAction(apply_action)

        menu.addSeparator()

        quit_action = QAction('Salir', menu)
        quit_action.triggered.connect(self.quit_requested.emit)
        menu.addAction(quit_action)

        self._menu = menu
        self.setContextMenu(menu)
        self.activated.connect(self._on_activated)

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            self.show_window_requested.emit()

    def notify(self, title: str, message: str) -> None:
        """Show a short tray notification."""
        self.showMessage(title, message, self.icon(), 4000)
