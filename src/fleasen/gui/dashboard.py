"""The main window: navigation rail, pages and the apply button."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from PyQt6.QtCore import QEvent, QRect, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor, QGuiApplication, QIcon
from PyQt6.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..utils import APP_NAME, APP_TAGLINE, get_icon_path, is_roblox_running
from . import icons
from .about_view import AboutView
from .activity_view import ActivityView
from .glass import GlassWindow, StatusChip, StatusPill, TitleBar
from .replacer_view import ReplacerView
from .settings_view import SettingsView
from .theme import (
    accent_for,
    build_stylesheet,
    glass_tint,
    set_reduced_motion,
    set_runtime_accent,
)

if TYPE_CHECKING:
    from PyQt6.QtGui import QCloseEvent, QResizeEvent

    from ..cache import SwapActivity
    from ..config import ConfigManager

__all__ = ['Dashboard']

# Small enough to park in a corner of a 720p screen, and every page
# reflows down to it.
_MIN_SIZE: Final = (560, 430)
_DEFAULT_SIZE: Final = (1060, 720)

# Width, in pixels, at which each piece of the chrome earns its space.
_RAIL_LABELS_FROM: Final = 880
_TITLE_HINT_FROM: Final = 1020
_APPLY_LABEL_FROM: Final = 700
_TITLE_PILL_FROM: Final = 780

_RAIL_WIDE: Final = 190
_RAIL_NARROW: Final = 60

# Qt's own "no maximum", used to undo a fixed width.
_UNBOUNDED: Final = 16777215

_PAGES: Final = (
    ('Reemplazos', 'swap', 'Reglas y cómo aplicarlas'),
    ('Actividad', 'activity', 'Qué se escribió y el registro'),
    ('Ajustes', 'sliders', 'Aspecto, arranque y mantenimiento'),
    ('Acerca de', 'info', 'Versión, créditos y cómo funciona'),
)


class Dashboard(GlassWindow):
    """The FleaSEN window."""

    quit_requested = pyqtSignal()
    hidden_to_tray = pyqtSignal()

    def __init__(
        self,
        config: ConfigManager,
        activity: SwapActivity,
        parent: QWidget | None = None,
    ) -> None:
        set_runtime_accent(config.accent)
        set_reduced_motion(config.reduce_motion)
        super().__init__(
            tint=glass_tint(config.glass_opacity),
            blur=config.glass_blur,
            parent=parent,
        )
        self._config = config
        self._activity = activity
        self._force_quit = False
        self._rail_labels = True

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
        self._apply_layout()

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

        self._apply_button = QPushButton('Aplicar')
        self._apply_button.setObjectName('Primary')
        self._apply_button.setIcon(icons.icon('play', 15, '#0b0b12'))
        self._apply_button.setIconSize(QSize(15, 15))
        self._apply_button.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._apply_button.setToolTip('Escribe los reemplazos del perfil activo en la caché')
        self._apply_button.clicked.connect(self.apply_now)
        self._title_bar.add_widget(self._apply_button)

        self.content.addWidget(self._title_bar)

        split = QHBoxLayout()
        split.setContentsMargins(0, 0, 0, 0)
        split.setSpacing(0)
        self.content.addLayout(split, 1)

        self._sidebar = QWidget()
        self._sidebar.setObjectName('Sidebar')
        self._sidebar.setFixedWidth(_RAIL_WIDE)
        self._sidebar_layout = QVBoxLayout(self._sidebar)
        self._sidebar_layout.setContentsMargins(11, 10, 11, 12)
        self._sidebar_layout.setSpacing(5)
        split.addWidget(self._sidebar)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._nav_buttons: list[QPushButton] = []
        for index, (text, glyph, hint) in enumerate(_PAGES):
            button = QPushButton(f'  {text}')
            button.setObjectName('NavButton')
            button.setProperty('glyph', glyph)
            button.setProperty('label', text)
            button.setCheckable(True)
            button.setToolTip(f'{text} — {hint}')
            button.setIcon(icons.icon(glyph, 17, '#b4b5bb'))
            button.setIconSize(QSize(17, 17))
            button.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            button.clicked.connect(lambda _=False, page=index: self.show_page(page))
            self._nav_group.addButton(button, index)
            self._sidebar_layout.addWidget(button)
            self._nav_buttons.append(button)

        self._sidebar_layout.addStretch(1)
        self._roblox_chip = StatusChip()
        self._sidebar_layout.addWidget(self._roblox_chip)

        self._page_host = QWidget()
        self._page_layout = QVBoxLayout(self._page_host)
        self._page_layout.setContentsMargins(18, 14, 18, 18)
        self._page_layout.setSpacing(0)
        split.addWidget(self._page_host, 1)

        self._pages = QStackedWidget()
        self._page_layout.addWidget(self._pages)

    def _build_pages(self) -> None:
        self.replacer_view = ReplacerView(self._config)
        self.activity_view = ActivityView(self._activity, self._config)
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
        self.replacer_view.run_finished.connect(self.refresh_status)
        self.settings_view.appearance_changed.connect(self.apply_theme)

        self._nav_buttons[0].setChecked(True)
        self._pages.setCurrentIndex(0)

    # Appearance

    def apply_theme(self) -> None:
        """Rebuild the stylesheet and the window backdrop from the settings."""
        set_runtime_accent(self._config.accent)
        set_reduced_motion(self._config.reduce_motion)
        self.setStyleSheet(build_stylesheet(self._config.accent, self._config.glass_opacity))
        self.refresh_glass(glass_tint(self._config.glass_opacity), blur=self._config.glass_blur)
        self.backdrop.configure(
            picture=self._config.background_picture,
            snow=self._config.snow_enabled and not self._config.reduce_motion,
            dim=self._config.background_dim,
        )
        self._paint_nav_icons()
        self.update()

    def _paint_nav_icons(self) -> None:
        """Recolour the rail icons so the checked page carries the accent."""
        accent = accent_for(self._config.accent).primary
        for index, button in enumerate(self._nav_buttons):
            glyph = str(button.property('glyph'))
            colour = accent if index == self._pages.currentIndex() else '#b4b5bb'
            button.setIcon(icons.icon(glyph, 17, colour))

    def show_page(self, index: int) -> None:
        """Switch to the page at *index* and sync the navigation rail."""
        index = max(0, min(self._pages.count() - 1, index))
        self._pages.setCurrentIndex(index)
        self._nav_buttons[index].setChecked(True)
        self._paint_nav_icons()

    # Responsive layout

    def resizeEvent(self, a0: QResizeEvent | None) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(a0)
        self._apply_layout()

    def changeEvent(self, a0: QEvent | None) -> None:  # noqa: N802 - Qt override
        super().changeEvent(a0)
        if a0 is None or a0.type() != QEvent.Type.WindowStateChange:
            return
        maximized = self.isMaximized()
        self._title_bar.set_maximized(maximized)
        self._sidebar.setObjectName('SidebarFlat' if maximized else 'Sidebar')
        style = self._sidebar.style()
        if style is not None:
            style.unpolish(self._sidebar)
            style.polish(self._sidebar)
        self.sync_window_state()

    def _apply_layout(self) -> None:
        """Fit the chrome and the pages to the width the window now has."""
        width = self.width()
        labels = width >= _RAIL_LABELS_FROM
        if labels != self._rail_labels:
            self._rail_labels = labels
            self._set_rail_labels(labels)

        self._title_bar.set_hint_visible(width >= _TITLE_HINT_FROM)
        self._status.setVisible(width >= _TITLE_PILL_FROM)

        wide_apply = width >= _APPLY_LABEL_FROM
        self._apply_button.setText('Aplicar' if wide_apply else '')
        if wide_apply:
            self._apply_button.setMaximumWidth(_UNBOUNDED)
            self._apply_button.setMinimumWidth(98)
        else:
            self._apply_button.setFixedWidth(40)

        margin = 18 if labels else 11
        self._page_layout.setContentsMargins(margin, 12, margin, margin)

        page_width = max(0, width - (_RAIL_WIDE if labels else _RAIL_NARROW) - margin * 2)
        for index in range(self._pages.count()):
            page = self._pages.widget(index)
            adapt = getattr(page, 'apply_layout', None)
            if callable(adapt):
                adapt(page_width)

    def _set_rail_labels(self, labels: bool) -> None:
        """Swap the sidebar between a labelled list and an icon rail."""
        self._sidebar.setFixedWidth(_RAIL_WIDE if labels else _RAIL_NARROW)
        self._sidebar_layout.setContentsMargins(*((11, 10, 11, 12) if labels else (9, 10, 9, 12)))
        for button in self._nav_buttons:
            label = str(button.property('label'))
            button.setObjectName('NavButton' if labels else 'NavRailButton')
            button.setText(f'  {label}' if labels else '')
            style = button.style()
            if style is not None:
                style.unpolish(button)
                style.polish(button)
        self._roblox_chip.set_compact(not labels)

    # Status

    def apply_now(self) -> None:
        """Show the rules page and start a swap run from there."""
        self.show_page(0)
        self.replacer_view.apply_now()

    def refresh_status(self) -> None:
        """Update the status pill, the apply button and the Roblox chip."""
        roblox = is_roblox_running()
        applied = self._activity.applied_count
        failed = self._activity.failed_count
        self.replacer_view.set_roblox_running(roblox)

        if roblox:
            self._status.set_state('busy', 'Roblox abierto')
            self._apply_button.setEnabled(False)
            self._apply_button.setToolTip('Cerrá Roblox: tiene la caché abierta mientras corre')
            self._roblox_chip.set_state(
                'busy', 'Roblox abierto', 'cerralo para poder escribir en la caché'
            )
        else:
            state = 'bad' if failed and not applied else ('on' if applied else 'off')
            self._status.set_state(state, f'{applied} aplicados')
            self._apply_button.setEnabled(True)
            self._apply_button.setToolTip('Escribe los reemplazos del perfil activo en la caché')
            self._roblox_chip.set_state(
                'on' if applied else 'off',
                'Roblox cerrado',
                f'{applied} aplicados · listo' if applied else 'listo para aplicar',
            )

    # Geometry and lifetime

    def _restore_geometry(self) -> None:
        stored = self._config.window_geometry
        parts = stored.split(',') if stored else []
        if len(parts) != 4:
            self.resize(*_DEFAULT_SIZE)
            self._centre_on_screen()
            return
        try:
            x, y, width, height = (int(part) for part in parts)
        except ValueError:
            self.resize(*_DEFAULT_SIZE)
            self._centre_on_screen()
            return
        width = max(width, _MIN_SIZE[0])
        height = max(height, _MIN_SIZE[1])
        rect = QRect(x, y, width, height)
        if not self._fits_a_screen(rect):
            self.resize(width, height)
            self._centre_on_screen()
            return
        self.setGeometry(rect)

    @staticmethod
    def _fits_a_screen(rect: QRect) -> bool:
        """Return whether *rect* still lands on a screen that exists."""
        return any(
            screen.availableGeometry().intersects(rect) for screen in QGuiApplication.screens()
        )

    def _centre_on_screen(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        size = self.size().boundedTo(available.size())
        self.resize(size)
        self.move(
            available.x() + (available.width() - size.width()) // 2,
            available.y() + (available.height() - size.height()) // 2,
        )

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
        self.replacer_view.shutdown()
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
