"""The activity page: live swaps and the rolling log."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Final

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..diagnostics import save_report
from ..proxy.trace import tracer
from ..utils import log_buffer, open_folder
from ..utils.paths import LOGS_DIR
from .glass import Card, heading, muted

if TYPE_CHECKING:
    from ..config import ConfigManager
    from ..proxy.replacer import AssetReplacer, ReplacementEvent

__all__ = ['ActivityView']

_MAX_FEED_ROWS: Final = 200
_MAX_LOG_LINES: Final = 2000


class _EventBridge(QObject):
    """Carry replacer events from the proxy thread to the interface thread.

    Asset IDs pass through Qt as 64-bit integers: current Roblox IDs do not fit
    in the 32-bit ``int`` a plain ``pyqtSignal(int)`` would use.
    """

    swapped = pyqtSignal(float, 'qlonglong', 'qlonglong')


class ActivityView(QWidget):
    """Show what the proxy has swapped and what it logged."""

    def __init__(
        self,
        replacer: AssetReplacer,
        config: ConfigManager | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._replacer = replacer
        self._config = config
        self._log_index = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        layout.addWidget(self._build_stats_card())
        layout.addWidget(self._build_feed_card(), 3)
        layout.addWidget(self._build_log_card(), 2)

        self._bridge = _EventBridge()
        self._bridge.swapped.connect(self._on_event)
        self._replacer.add_listener(self._forward_event)

        for event in self._replacer.recent_activity():
            self._append_feed_row(event.timestamp, event.target_id, event.replacement_id)
        self._refresh_counters()

        self._log_timer = QTimer(self)
        self._log_timer.setInterval(700)
        self._log_timer.timeout.connect(self._drain_log)
        self._log_timer.start()
        self._drain_log()

    # Construction

    def _build_stats_card(self) -> QWidget:
        card = Card(tight=True)
        row = QHBoxLayout()
        row.setSpacing(28)

        self._applied_label = QLabel('0')
        self._applied_label.setObjectName('StatBig')
        self._removed_label = QLabel('0')
        self._removed_label.setObjectName('StatBig')
        self._rules_label = QLabel('0')
        self._rules_label.setObjectName('StatBig')

        for value, caption in (
            (self._applied_label, 'Cambios aplicados'),
            (self._removed_label, 'Objetos quitados'),
            (self._rules_label, 'Reglas activas'),
        ):
            block = QVBoxLayout()
            block.setSpacing(0)
            block.addWidget(value)
            block.addWidget(muted(caption))
            row.addLayout(block)

        row.addStretch(1)

        reset = QPushButton('Reiniciar contadores')
        reset.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        reset.clicked.connect(self._reset_counters)
        row.addWidget(reset)

        card.body.addLayout(row)

        self._health_label = muted('Sin conexiones todavia.')
        self._health_label.setWordWrap(True)
        card.add(self._health_label)
        return card

    def _build_feed_card(self) -> QWidget:
        card = Card()
        header = QHBoxLayout()
        header.addWidget(heading('Cambios en vivo', sub=True))
        header.addStretch(1)
        clear = QPushButton('Limpiar')
        clear.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        clear.clicked.connect(lambda: self._feed.setRowCount(0))
        header.addWidget(clear)
        card.body.addLayout(header)

        self._feed = QTableWidget(0, 3)
        self._feed.setHorizontalHeaderLabels(['Hora', 'Puesta', 'Entregada'])
        vertical_header = self._feed.verticalHeader()
        if vertical_header is not None:
            vertical_header.setVisible(False)
        self._feed.setShowGrid(False)
        self._feed.setFrameShape(QFrame.Shape.NoFrame)
        self._feed.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._feed.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._feed.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        feed_header = self._feed.horizontalHeader()
        if feed_header is not None:
            feed_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
            feed_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            feed_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self._feed.setColumnWidth(0, 90)
        card.add(self._feed, 1)

        self._feed_hint = muted(
            'Entra a un juego con el proxy encendido; cada intercambio aparecerá aquí.'
        )
        card.add(self._feed_hint)
        return card

    def _build_log_card(self) -> QWidget:
        card = Card()
        header = QHBoxLayout()
        header.addWidget(heading('Registro', sub=True))
        header.addStretch(1)

        self._log_filter = QLineEdit()
        self._log_filter.setPlaceholderText('Filtrar…')
        self._log_filter.setMaximumWidth(180)
        self._log_filter.textChanged.connect(self._reload_log)
        header.addWidget(self._log_filter)

        self._autoscroll = QCheckBox('Seguir')
        self._autoscroll.setChecked(True)
        header.addWidget(self._autoscroll)

        folder = QPushButton('Abrir carpeta')
        folder.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        folder.clicked.connect(lambda: open_folder(LOGS_DIR))
        header.addWidget(folder)

        report = QPushButton('Guardar informe')
        report.setToolTip(
            'Escribe un informe con ajustes, certificados y el estado de cada conexión'
        )
        report.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        report.clicked.connect(self._save_report)
        header.addWidget(report)

        card.body.addLayout(header)

        self._log_view = QPlainTextEdit()
        self._log_view.setReadOnly(True)
        self._log_view.setMaximumBlockCount(_MAX_LOG_LINES)
        card.add(self._log_view, 1)
        return card

    # Events

    def _forward_event(self, event: ReplacementEvent) -> None:
        """Receive one event on the proxy thread and hand it to Qt."""
        self._bridge.swapped.emit(event.timestamp, event.target_id, event.replacement_id)

    def _on_event(self, timestamp: float, target_id: int, replacement_id: int) -> None:
        self._append_feed_row(timestamp, target_id, replacement_id)
        self._refresh_counters()

    def _append_feed_row(self, timestamp: float, target_id: int, replacement_id: int) -> None:
        while self._feed.rowCount() >= _MAX_FEED_ROWS:
            self._feed.removeRow(self._feed.rowCount() - 1)
        self._feed.insertRow(0)
        clock = time.strftime('%H:%M:%S', time.localtime(timestamp))
        self._feed.setItem(0, 0, QTableWidgetItem(clock))
        self._feed.setItem(0, 1, QTableWidgetItem(str(target_id)))
        delivered = 'quitada' if replacement_id == 0 else str(replacement_id)
        self._feed.setItem(0, 2, QTableWidgetItem(delivered))
        self._feed_hint.setVisible(False)

    def _refresh_counters(self) -> None:
        self._applied_label.setText(str(self._replacer.applied_count))
        self._removed_label.setText(str(self._replacer.removed_count))
        replacements, removals = self._replacer.current_rules()
        self._rules_label.setText(str(len(replacements) + len(removals)))

    def refresh(self) -> None:
        """Refresh the counters, for callers outside this page."""
        self._refresh_counters()

    def _reset_counters(self) -> None:
        self._replacer.reset('counters cleared from the interface')
        self._feed.setRowCount(0)
        self._feed_hint.setVisible(True)
        self._refresh_counters()

    # Log

    def _matches(self, line: str) -> bool:
        needle = self._log_filter.text().strip().casefold()
        return not needle or needle in line.casefold()

    def _refresh_health(self) -> None:
        """Show what the proxy is seeing right now, per intercepted host."""
        health = tracer.health()
        if not health:
            self._health_label.setText(
                'Sin conexiones todavia. Enciende el proxy y entra a un juego.'
            )
            return

        parts: list[str] = []
        for host, values in sorted(health.items()):
            short = host.split('.')[0]
            line = (
                f'{short}: {values.get("connects", 0)} conexiones · '
                f'{values.get("sessions", 0)} sesiones · '
                f'{values.get("aborts", 0)} rechazos · '
                f'{values.get("idle_sessions", 0)} sin usar'
            )
            if values.get('bypassed'):
                line += ' · SIN INTERCEPTAR'
            parts.append(line)

        phases = tracer.live_phases()
        live = ', '.join(f'{key.split("/")[-1]} {count}' for key, count in sorted(phases.items()))
        self._health_label.setText('   |   '.join(parts) + f'   |   en curso: {live or "nada"}')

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
            f'Guardado en:\n{target}\n\nAdjunta ese archivo para que se pueda leer '
            'qué pasó conexión por conexión.',
        )

    def _drain_log(self) -> None:
        self._refresh_health()
        entries = log_buffer.get_since(self._log_index)
        if not entries:
            return
        self._log_index += len(entries)
        visible = [line for line in entries if self._matches(line)]
        if not visible:
            return
        self._log_view.appendPlainText('\n'.join(visible))
        if self._autoscroll.isChecked():
            scrollbar = self._log_view.verticalScrollBar()
            if scrollbar is not None:
                scrollbar.setValue(scrollbar.maximum())

    def _reload_log(self) -> None:
        entries = log_buffer.get_all()
        self._log_index = len(entries)
        self._log_view.setPlainText('\n'.join(line for line in entries if self._matches(line)))

    def shutdown(self) -> None:
        """Detach from the replacer and stop polling."""
        self._log_timer.stop()
        self._replacer.remove_listener(self._forward_event)
