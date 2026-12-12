"""The settings page."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ..config import DEFAULT_SETTINGS
from ..diagnostics import save_report
from ..utils import CONFIG_DIR, delete_cache, log_buffer, open_folder
from ..utils.autostart import is_autostart_enabled, set_autostart
from . import icons
from .glass import Card, Divider, FlowLayout, Switch, faint, muted
from .theme import ACCENTS

if TYPE_CHECKING:
    from ..config import ConfigManager

__all__ = ['SettingsView']

_NARROW_FROM: Final = 560
_LABEL_WIDE: Final = 180
_LABEL_NARROW: Final = 110


class SettingsView(QWidget):
    """Edit every stored setting."""

    appearance_changed = pyqtSignal()

    def __init__(self, config: ConfigManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._config = config
        self._loading = True
        self._narrow = False
        self._cards: list[Card] = []
        self._row_labels: list[QLabel] = []

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        viewport = scroll.viewport()
        if viewport is not None:
            viewport.setObjectName('ScrollViewport')
            # Scoped to this widget by object name: an unqualified rule
            # here would cascade onto every button and field inside the
            # page and strip their backgrounds.
            viewport.setStyleSheet('QWidget#ScrollViewport { background: transparent; }')
        outer.addWidget(scroll)

        body = QWidget()
        body.setObjectName('ScrollBody')
        body.setStyleSheet('QWidget#ScrollBody { background: transparent; }')
        self._body = QVBoxLayout(body)
        self._body.setContentsMargins(0, 0, 8, 0)
        self._body.setSpacing(12)
        scroll.setWidget(body)

        self._build_roblox()
        self._build_appearance()
        self._build_shell()
        self._build_diagnostics()
        self._build_maintenance()
        self._body.addStretch(1)

        self.reload()
        self._loading = False

    # Helpers

    def _section(self, title: str, description: str, glyph: str) -> Card:
        card = Card()
        card.header(title, description, glyph=glyph)
        card.add(Divider())
        self._body.addWidget(card)
        self._cards.append(card)
        return card

    @staticmethod
    def _toggle(card: Card, text: str, tooltip: str) -> Switch:
        box = Switch(text)
        box.setToolTip(tooltip)
        card.add(box)
        return box

    def _labelled(self, card: Card, text: str, widget: QWidget, hint: str = '') -> None:
        row = QHBoxLayout()
        row.setSpacing(10)
        label = QLabel(text)
        label.setMinimumWidth(_LABEL_WIDE)
        self._row_labels.append(label)
        row.addWidget(label)
        row.addWidget(widget, 1)
        if hint:
            row.addWidget(muted(hint), 1)
        card.body.addLayout(row)

    def _slider_row(
        self,
        card: Card,
        text: str,
        slider: QSlider,
        value_label: QLabel,
    ) -> None:
        row = QHBoxLayout()
        row.setSpacing(10)
        label = QLabel(text)
        label.setMinimumWidth(_LABEL_WIDE)
        self._row_labels.append(label)
        row.addWidget(label)
        slider.setMinimumWidth(130)
        row.addWidget(slider, 1)
        value_label.setMinimumWidth(42)
        value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(value_label)
        card.body.addLayout(row)

    # Sections

    def _build_roblox(self) -> None:
        card = self._section(
            'Roblox',
            'FleaSEN escribe los reemplazos dentro de la caché del cliente, '
            'así que Roblox tiene que estar cerrado al aplicarlos.',
            'database',
        )

        self._close_roblox_on_exit = self._toggle(
            card,
            'Cerrar Roblox al salir de FleaSEN',
            'Útil si querés aplicar reemplazos justo después de cerrar el cliente',
        )
        self._close_roblox_on_exit.toggled.connect(
            lambda value: self._store('close_roblox_on_exit', value)
        )

        self._protect_entries = self._toggle(
            card,
            'Proteger las entradas escritas',
            'Las guarda como archivo de sólo lectura para que el cliente no las pise. '
            'Si Roblox igual las reescribe, queda en el registro',
        )
        self._protect_entries.toggled.connect(lambda value: self._store('protect_entries', value))

        card.add(
            faint(
                'Vaciar la caché borra los reemplazos escritos: después de hacerlo hay que '
                'volver a entrar al juego con el objeto puesto y aplicar otra vez.'
            )
        )

    def _build_appearance(self) -> None:
        card = self._section(
            'Aspecto',
            'Color, transparencia, fondo y movimiento de la ventana.',
            'layers',
        )

        self._accent = QComboBox()
        for accent in ACCENTS:
            self._accent.addItem(accent.label, accent.key)
        self._accent.currentIndexChanged.connect(self._on_accent_changed)
        self._labelled(card, 'Color de acento', self._accent)

        self._opacity = QSlider(Qt.Orientation.Horizontal)
        self._opacity.setRange(35, 100)
        self._opacity_value = QLabel('')
        self._opacity_value.setObjectName('Muted')
        self._opacity.valueChanged.connect(self._on_opacity_changed)
        self._slider_row(card, 'Opacidad del cristal', self._opacity, self._opacity_value)

        self._dim = QSlider(Qt.Orientation.Horizontal)
        self._dim.setRange(0, 100)
        self._dim_value = QLabel('68%')
        self._dim_value.setObjectName('Muted')
        self._dim.valueChanged.connect(self._on_dim_changed)
        self._slider_row(card, 'Oscurecer el fondo', self._dim, self._dim_value)

        card.add(Divider())

        self._glass_blur = self._toggle(
            card,
            'Desenfocar el fondo de la ventana',
            'Apágalo si la ventana se mueve a tirones',
        )
        self._glass_blur.toggled.connect(self._on_blur_changed)

        self._background_picture = self._toggle(
            card,
            'Fondo con imagen',
            'Usa la imagen de fondo que trae FleaSEN detrás de todo',
        )
        self._background_picture.toggled.connect(
            lambda value: self._store_appearance('background_picture', value)
        )

        self._snow = self._toggle(
            card,
            'Nieve cayendo',
            'Partículas ligeras sobre el fondo; se detienen solas cuando la ventana no se ve',
        )
        self._snow.toggled.connect(lambda value: self._store_appearance('snow_enabled', value))

        self._reduce_motion = self._toggle(
            card,
            'Reducir animaciones',
            'Quita la nieve y los desplazamientos suaves de los controles',
        )
        self._reduce_motion.toggled.connect(
            lambda value: self._store_appearance('reduce_motion', value)
        )

    def _build_shell(self) -> None:
        card = self._section(
            'Aplicación',
            'Cómo arranca y cómo se esconde FleaSEN.',
            'sliders',
        )

        self._open_dashboard = self._toggle(
            card,
            'Abrir la ventana al arrancar',
            'Si se apaga, FleaSEN empieza sólo en la bandeja',
        )
        self._open_dashboard.toggled.connect(
            lambda value: self._store('open_dashboard_on_launch', value)
        )

        self._close_to_tray = self._toggle(
            card,
            'Cerrar a la bandeja',
            'El botón de cerrar esconde la ventana en vez de salir',
        )
        self._close_to_tray.toggled.connect(lambda value: self._store('close_to_tray', value))

        self._show_notifications = self._toggle(
            card,
            'Mostrar avisos de la bandeja',
            'Notificaciones cortas al aplicar, al cerrar Roblox o al fallar',
        )
        self._show_notifications.toggled.connect(
            lambda value: self._store('show_notifications', value)
        )

        self._run_on_boot = self._toggle(
            card,
            'Arrancar con Windows',
            'Añade una entrada de inicio para este usuario',
        )
        self._run_on_boot.toggled.connect(self._on_run_on_boot_changed)

    def _build_diagnostics(self) -> None:
        card = self._section(
            'Diagnóstico',
            'Para cuando un reemplazo no sale: deja por escrito qué pasó regla por regla.',
            'activity',
        )

        host = QWidget()
        row = FlowLayout(host)
        report = self._action_button(
            'layers',
            'Guardar informe',
            'Ajustes, reglas activas, estado de la caché de Roblox y el registro',
        )
        report.clicked.connect(self._save_report)
        row.addWidget(report)
        card.add(host)
        card.add(
            faint(
                'El informe se guarda junto al registro. Adjúntalo tal cual: dice cuántas '
                'entradas tiene la caché y en qué se quedó cada regla.'
            )
        )

    def _build_maintenance(self) -> None:
        card = self._section(
            'Mantenimiento',
            'Archivos de FleaSEN y caché de Roblox.',
            'folder',
        )

        host = QWidget()
        row = FlowLayout(host)
        for glyph, text, tooltip, handler, name, colour in (
            (
                'trash',
                'Vaciar caché de Roblox',
                'Borra rbx-storage.db ahora, y con él los reemplazos ya escritos',
                self._delete_cache,
                '',
                '#d8d9e0',
            ),
            (
                'folder',
                'Abrir carpeta de datos',
                'Ajustes, perfiles, registros y copias de las entradas originales',
                self._open_config_dir,
                '',
                '#d8d9e0',
            ),
            (
                'refresh',
                'Restablecer ajustes',
                'Devuelve cada ajuste a su valor de fábrica; los perfiles se quedan',
                self._reset_settings,
                'Danger',
                '#f87171',
            ),
        ):
            button = self._action_button(glyph, text, tooltip, name=name, colour=colour)
            button.clicked.connect(handler)
            row.addWidget(button)
        card.add(host)

    @staticmethod
    def _action_button(
        glyph: str,
        text: str,
        tooltip: str,
        *,
        name: str = '',
        colour: str = '#d8d9e0',
    ) -> QPushButton:
        """Return a labelled button carrying the painted icon *glyph*."""
        button = QPushButton(text)
        if name:
            button.setObjectName(name)
        button.setIcon(icons.icon(glyph, 16, colour))
        button.setIconSize(QSize(16, 16))
        button.setToolTip(tooltip)
        button.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        return button

    # Responsive layout

    def apply_layout(self, width: int) -> None:
        """Fit this page to the width it has been given."""
        narrow = width < _NARROW_FROM
        if narrow == self._narrow:
            return
        self._narrow = narrow
        for label in self._row_labels:
            label.setMinimumWidth(_LABEL_NARROW if narrow else _LABEL_WIDE)
        for card in self._cards:
            card.set_compact(narrow)

    # State

    def reload(self) -> None:
        """Load every control from the stored settings."""
        previous = self._loading
        self._loading = True
        try:
            config = self._config
            self._close_roblox_on_exit.setChecked(config.close_roblox_on_exit)
            self._protect_entries.setChecked(config.protect_entries)

            accent_index = self._accent.findData(config.accent)
            self._accent.setCurrentIndex(max(0, accent_index))
            self._opacity.setValue(config.glass_opacity)
            self._opacity_value.setText(f'{config.glass_opacity}%')
            self._glass_blur.setChecked(config.glass_blur)
            self._reduce_motion.setChecked(config.reduce_motion)
            self._background_picture.setChecked(config.background_picture)
            self._snow.setChecked(config.snow_enabled)
            self._dim.setValue(config.background_dim)
            self._dim_value.setText(f'{config.background_dim}%')

            self._open_dashboard.setChecked(config.open_dashboard_on_launch)
            self._close_to_tray.setChecked(config.close_to_tray)
            self._show_notifications.setChecked(config.show_notifications)
            self._run_on_boot.setChecked(config.run_on_boot and is_autostart_enabled())
        finally:
            self._loading = previous

    def _store(self, key: str, value: object) -> None:
        if self._loading:
            return
        setattr(self._config, key, value)

    def _on_accent_changed(self) -> None:
        if self._loading:
            return
        key = self._accent.currentData()
        if isinstance(key, str):
            self._config.accent = key
            self.appearance_changed.emit()

    def _on_opacity_changed(self, value: int) -> None:
        self._opacity_value.setText(f'{value}%')
        if self._loading:
            return
        self._config.glass_opacity = value
        self.appearance_changed.emit()

    def _on_blur_changed(self, value: bool) -> None:
        if self._loading:
            return
        self._config.glass_blur = value
        self.appearance_changed.emit()

    def _store_appearance(self, key: str, value: object) -> None:
        if self._loading:
            return
        setattr(self._config, key, value)
        self.appearance_changed.emit()

    def _on_dim_changed(self, value: int) -> None:
        self._dim_value.setText(f'{value}%')
        if self._loading:
            return
        self._config.background_dim = value
        self.appearance_changed.emit()

    def _save_report(self) -> None:
        try:
            target = save_report(self._config)
        except OSError as exc:
            QMessageBox.warning(self, 'Informe de diagnóstico', f'No se pudo escribir: {exc}')
            return
        open_folder(target.parent)
        QMessageBox.information(
            self,
            'Informe de diagnóstico',
            f'Guardado en:\n{target}',
        )

    def _on_run_on_boot_changed(self, value: bool) -> None:
        if self._loading:
            return
        if not set_autostart(value):
            QMessageBox.warning(
                self,
                'Arrancar con Windows',
                'Windows no dejó escribir la entrada de inicio.',
            )
            self._loading = True
            self._run_on_boot.setChecked(is_autostart_enabled())
            self._loading = False
            return
        self._config.run_on_boot = value

    # Actions

    def _delete_cache(self) -> None:
        answer = QMessageBox.question(
            self,
            'Caché de Roblox',
            'Vaciar la caché borra los reemplazos ya escritos. ¿Seguir?',
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        messages = delete_cache()
        for message in messages:
            log_buffer.log('Cache', message)
        QMessageBox.information(
            self,
            'Caché de Roblox',
            '\n'.join(messages) if messages else 'No había nada que borrar.',
        )

    def _open_config_dir(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        open_folder(CONFIG_DIR)

    def _reset_settings(self) -> None:
        answer = QMessageBox.question(
            self,
            'Restablecer ajustes',
            '¿Devolver todos los ajustes a su valor de fábrica? Los perfiles no se tocan.',
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        keep = {'active_profile', 'enabled_profiles', 'window_geometry', 'first_run_complete'}
        for key, value in DEFAULT_SETTINGS.items():
            if key in keep:
                continue
            setattr(self._config, key, value)
        set_autostart(False)
        self.reload()
        self.appearance_changed.emit()
