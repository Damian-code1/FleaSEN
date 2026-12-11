"""The settings page."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..config import DEFAULT_SETTINGS
from ..diagnostics import save_report
from ..proxy.trace import tracer
from ..utils import CONFIG_DIR, delete_cache, log_buffer, open_folder
from ..utils.autostart import is_autostart_enabled, set_autostart
from .glass import Card, heading, muted
from .theme import ACCENTS

if TYPE_CHECKING:
    from ..config import ConfigManager

__all__ = ['SettingsView']

_TRANSPORT_MODES: Final = (
    ('auto', 'Automático (recomendado)'),
    ('direct_ip', 'IP directa'),
    ('system_proxy', 'Proxy del sistema'),
)


class SettingsView(QWidget):
    """Edit every stored setting."""

    appearance_changed = pyqtSignal()
    proxy_restart_needed = pyqtSignal()

    def __init__(self, config: ConfigManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._config = config
        self._loading = True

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
        self._body.setSpacing(14)
        scroll.setWidget(body)

        self._build_interception()
        self._build_roblox()
        self._build_appearance()
        self._build_shell()
        self._build_advanced()
        self._build_diagnostics()
        self._build_maintenance()
        self._body.addStretch(1)

        self.reload()
        self._loading = False

    # Helpers

    def _section(self, title: str, description: str) -> Card:
        card = Card()
        card.add(heading(title, sub=True))
        card.add(muted(description))
        self._body.addWidget(card)
        return card

    def _toggle(self, card: Card, text: str, tooltip: str) -> QCheckBox:
        box = QCheckBox(text)
        box.setToolTip(tooltip)
        card.add(box)
        return box

    @staticmethod
    def _labelled(card: Card, text: str, widget: QWidget, hint: str = '') -> None:
        row = QHBoxLayout()
        row.setSpacing(10)
        label = QLabel(text)
        label.setMinimumWidth(190)
        row.addWidget(label)
        row.addWidget(widget)
        if hint:
            row.addWidget(muted(hint), 1)
        else:
            row.addStretch(1)
        card.body.addLayout(row)

    # Sections

    def _build_interception(self) -> None:
        card = self._section(
            'Interceptación',
            'Controla el proxy local que reescribe los lotes de descarga de Roblox.',
        )
        self._proxy_enabled = self._toggle(
            card,
            'Mantener el proxy encendido',
            'Si se apaga, Roblox vuelve a cargar los objetos originales',
        )
        self._proxy_enabled.toggled.connect(
            lambda value: self._store('proxy_enabled', value, restart=True)
        )

    def _build_roblox(self) -> None:
        card = self._section(
            'Roblox',
            'Qué hace FleaSEN con el cliente cuando entra o sale un juego.',
        )
        self._clear_cache_on_launch = self._toggle(
            card,
            'Vaciar la caché de Roblox al entrar',
            'Obliga a Roblox a volver a pedir los objetos, que es cuando se cambian',
        )
        self._clear_cache_on_launch.toggled.connect(
            lambda value: self._store('clear_cache_on_launch', value)
        )

        self._auto_relaunch = self._toggle(
            card,
            'Relanzar Roblox con el proxy puesto',
            'Vuelve a abrir el cliente con las variables de proxy cuando lo detecta',
        )
        self._auto_relaunch.toggled.connect(
            lambda value: self._store('auto_relaunch_roblox', value)
        )

        self._close_roblox_on_exit = self._toggle(
            card,
            'Cerrar Roblox al salir de FleaSEN',
            'Evita dejar un cliente apuntando a un proxy que ya no existe',
        )
        self._close_roblox_on_exit.toggled.connect(
            lambda value: self._store('close_roblox_on_exit', value)
        )

        self._auto_delete_cache_on_exit = self._toggle(
            card,
            'Vaciar la caché al salir',
            'Deja Roblox limpio de los objetos cambiados',
        )
        self._auto_delete_cache_on_exit.toggled.connect(
            lambda value: self._store('auto_delete_cache_on_exit', value)
        )

    def _build_appearance(self) -> None:
        card = self._section('Aspecto', 'Color, transparencia y movimiento de la ventana.')

        self._accent = QComboBox()
        for accent in ACCENTS:
            self._accent.addItem(accent.label, accent.key)
        self._accent.currentIndexChanged.connect(self._on_accent_changed)
        self._labelled(card, 'Color de acento', self._accent)

        self._opacity = QSlider(Qt.Orientation.Horizontal)
        self._opacity.setRange(35, 100)
        self._opacity.setMinimumWidth(220)
        self._opacity_value = QLabel('')
        self._opacity_value.setObjectName('Muted')
        self._opacity.valueChanged.connect(self._on_opacity_changed)
        row = QHBoxLayout()
        row.setSpacing(10)
        opacity_label = QLabel('Opacidad del cristal')
        opacity_label.setMinimumWidth(190)
        row.addWidget(opacity_label)
        row.addWidget(self._opacity)
        row.addWidget(self._opacity_value)
        row.addStretch(1)
        card.body.addLayout(row)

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

        self._dim = QSlider(Qt.Orientation.Horizontal)
        self._dim.setRange(0, 100)
        self._dim_value = muted('68%')
        self._dim_value.setMinimumWidth(44)
        self._dim.valueChanged.connect(self._on_dim_changed)
        dim_row = QHBoxLayout()
        dim_row.setSpacing(10)
        dim_label = QLabel('Oscurecer el fondo')
        dim_label.setMinimumWidth(190)
        dim_row.addWidget(dim_label)
        dim_row.addWidget(self._dim, 1)
        dim_row.addWidget(self._dim_value)
        card.body.addLayout(dim_row)

        self._reduce_motion = self._toggle(
            card,
            'Reducir animaciones',
            'Quita los desplazamientos suaves de las páginas',
        )
        self._reduce_motion.toggled.connect(lambda value: self._store('reduce_motion', value))

    def _build_shell(self) -> None:
        card = self._section('Aplicación', 'Cómo arranca y cómo se esconde FleaSEN.')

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
            'Notificaciones cortas al encender, apagar o fallar',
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

    def _build_advanced(self) -> None:
        card = self._section(
            'Avanzado',
            'Transporte hacia los servidores de Roblox. Cámbialo sólo si algo no conecta.',
        )

        self._transport = QComboBox()
        for key, label in _TRANSPORT_MODES:
            self._transport.addItem(label, key)
        self._transport.currentIndexChanged.connect(self._on_transport_changed)
        self._labelled(card, 'Transporte de salida', self._transport)

        self._asset_connections = QSpinBox()
        self._asset_connections.setRange(1, 64)
        self._asset_connections.valueChanged.connect(
            lambda value: self._store('max_assetdelivery_connections', value, restart=True)
        )
        self._labelled(card, 'Conexiones a assetdelivery', self._asset_connections)

        self._cdn_connections = QSpinBox()
        self._cdn_connections.setRange(1, 128)
        self._cdn_connections.valueChanged.connect(
            lambda value: self._store('max_cdn_connections', value, restart=True)
        )
        self._labelled(card, 'Conexiones al CDN', self._cdn_connections)

        self._passthrough = self._toggle(
            card,
            'Reenviar las respuestas sin tocarlas (recomendado)',
            'Copia cabeceras y troceado byte a byte; apágalo sólo para depurar',
        )
        self._passthrough.toggled.connect(
            lambda value: self._store('wire_preserving_passthrough', value, restart=True)
        )

    def _build_diagnostics(self) -> None:
        card = self._section(
            'Diagnóstico',
            'Para cuando Roblox no carga: deja por escrito qué hace cada conexión.',
        )

        self._debug_logging = self._toggle(
            card,
            'Registro detallado de cada conexión',
            'Escribe cada fase de cada conexión en el registro; déjalo apagado en el día a día',
        )
        self._debug_logging.toggled.connect(self._on_debug_logging_changed)

        self._tunnel_only = self._toggle(
            card,
            'Modo túnel: no interceptar nada',
            'FleaSEN reenvía todo sin tocarlo y sin aplicar reemplazos; '
            'si el juego carga bien así, el problema está en la interceptación',
        )
        self._tunnel_only.toggled.connect(
            lambda value: self._store('tunnel_only_mode', value, restart=True)
        )

        row = QHBoxLayout()
        row.setSpacing(8)
        report = QPushButton('Guardar informe de diagnóstico')
        report.setToolTip('Ajustes, certificados de Roblox, conexiones en vivo y el registro')
        report.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        report.clicked.connect(self._save_report)
        row.addWidget(report)
        row.addStretch(1)
        card.body.addLayout(row)

        card.add(
            muted(
                'El informe se guarda junto al registro. Adjúntalo tal cual: dice si el '
                'certificado está dentro del Roblox que se ejecuta y en qué fase se '
                'queda cada conexión.'
            )
        )

    def _build_maintenance(self) -> None:
        card = self._section('Mantenimiento', 'Archivos de FleaSEN y caché de Roblox.')
        row = QHBoxLayout()
        row.setSpacing(8)

        for text, tooltip, handler in (
            ('Vaciar caché de Roblox', 'Borra rbx-storage.db ahora mismo', self._delete_cache),
            ('Abrir carpeta de datos', 'Ajustes, perfiles, registros y CA', self._open_config_dir),
        ):
            button = QPushButton(text)
            button.setToolTip(tooltip)
            button.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            button.clicked.connect(handler)
            row.addWidget(button)

        reset = QPushButton('Restablecer ajustes')
        reset.setObjectName('Danger')
        reset.setToolTip('Devuelve cada ajuste a su valor de fábrica; los perfiles se quedan')
        reset.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        reset.clicked.connect(self._reset_settings)
        row.addWidget(reset)

        row.addStretch(1)
        card.body.addLayout(row)

    # State

    def reload(self) -> None:
        """Load every control from the stored settings."""
        previous = self._loading
        self._loading = True
        try:
            config = self._config
            self._proxy_enabled.setChecked(config.proxy_enabled)
            self._clear_cache_on_launch.setChecked(config.clear_cache_on_launch)
            self._auto_relaunch.setChecked(config.auto_relaunch_roblox)
            self._close_roblox_on_exit.setChecked(config.close_roblox_on_exit)
            self._auto_delete_cache_on_exit.setChecked(config.auto_delete_cache_on_exit)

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

            transport_index = self._transport.findData(config.upstream_transport_mode)
            self._transport.setCurrentIndex(max(0, transport_index))
            self._asset_connections.setValue(config.max_assetdelivery_connections)
            self._cdn_connections.setValue(config.max_cdn_connections)
            self._passthrough.setChecked(config.wire_preserving_passthrough)
            self._debug_logging.setChecked(config.debug_logging)
            self._tunnel_only.setChecked(config.tunnel_only_mode)
        finally:
            self._loading = previous

    def _store(self, key: str, value: object, *, restart: bool = False) -> None:
        if self._loading:
            return
        setattr(self._config, key, value)
        if restart:
            self.proxy_restart_needed.emit()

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

    def _on_transport_changed(self) -> None:
        if self._loading:
            return
        key = self._transport.currentData()
        if isinstance(key, str):
            self._config.upstream_transport_mode = key
            self.proxy_restart_needed.emit()

    def _on_debug_logging_changed(self, value: bool) -> None:
        if self._loading:
            return
        self._config.debug_logging = value
        tracer.set_enabled(value)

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
        tracer.set_enabled(self._config.debug_logging)
        self.reload()
        self.appearance_changed.emit()
        self.proxy_restart_needed.emit()
