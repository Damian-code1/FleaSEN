"""The activity page: what the swapper wrote, and the rolling log."""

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

from ..cache import SwapStatus
from ..cache.service import count_cached_entries
from ..diagnostics import save_report
from ..utils import is_roblox_running, log_buffer, open_folder
from ..utils.paths import LOGS_DIR
from .glass import Card, heading, muted

if TYPE_CHECKING:
    from ..cache import SwapActivity, SwapRecord
    from ..config import ConfigManager

__all__ = ['ActivityView']

_MAX_FEED_ROWS: Final = 200
_MAX_LOG_LINES: Final = 2000
_STATUS_WORDS: Final = {
    SwapStatus.APPLIED.value: 'aplicado',
    SwapStatus.ALREADY_APPLIED.value: 'ya estaba',
    SwapStatus.NOT_CACHED.value: 'falta cargarlo en el juego',
    SwapStatus.FAILED.value: 'falló',
}


class _RecordBridge(QObject):
    """Carry one record from the swap thread to the interface thread."""

    arrived = pyqtSignal(object)


class ActivityView(QWidget):
    """Show what FleaSEN wrote into the cache and what it logged."""

    def __init__(
        self,
        activity: SwapActivity,
        config: ConfigManager | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._activity = activity
        self._config = config
        self._log_index = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        layout.addWidget(self._build_stats_card())
        layout.addWidget(self._build_feed_card(), 3)
        layout.addWidget(self._build_log_card(), 2)

        self._bridge = _RecordBridge()
        self._bridge.arrived.connect(self._on_record)
        self._activity.add_listener(self._forward_record)

        for record in self._activity.recent():
            self._append_feed_row(record)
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
        self._pending_label = QLabel('0')
        self._pending_label.setObjectName('StatBig')
        self._failed_label = QLabel('0')
        self._failed_label.setObjectName('StatBig')
        self._rules_label = QLabel('0')
        self._rules_label.setObjectName('StatBig')

        for value, caption in (
            (self._applied_label, 'Cambios escritos'),
            (self._pending_label, 'Esperando carga'),
            (self._failed_label, 'Fallidos'),
            (self._rules_label, 'Reglas activas'),
        ):
            block = QVBoxLayout()
            block.setSpacing(0)
            block.addWidget(value)
            block.addWidget(muted(caption))
            row.addLayout(block)

        row.addStretch(1)

        check = QPushButton('Revisar caché')
        check.setToolTip('Cuenta las entradas que Roblox tiene guardadas en esta máquina')
        check.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        check.clicked.connect(self._check_cache)
        row.addWidget(check)

        reset = QPushButton('Reiniciar contadores')
        reset.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        reset.clicked.connect(self._reset_counters)
        row.addWidget(reset)

        card.body.addLayout(row)

        self._cache_label = muted('Pulsá «Revisar caché» para ver qué hay guardado.')
        self._cache_label.setWordWrap(True)
        card.add(self._cache_label)
        return card

    def _build_feed_card(self) -> QWidget:
        card = Card()
        header = QHBoxLayout()
        header.addWidget(heading('Cambios escritos', sub=True))
        header.addStretch(1)
        clear = QPushButton('Limpiar')
        clear.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        clear.clicked.connect(lambda: self._feed.setRowCount(0))
        header.addWidget(clear)
        card.body.addLayout(header)

        self._feed = QTableWidget(0, 4)
        self._feed.setHorizontalHeaderLabels(['Hora', 'Puesta', 'Entregada', 'Estado'])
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
            feed_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
            feed_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
            feed_header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self._feed.setColumnWidth(0, 90)
        self._feed.setColumnWidth(1, 140)
        self._feed.setColumnWidth(2, 140)
        card.add(self._feed, 1)

        self._feed_hint = muted(
            'Pegá tu cookie en la página de reemplazos y pulsá «Aplicar»; '
            'cada regla aparece acá con lo que pasó.'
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
        report.setToolTip('Escribe un informe con ajustes, reglas, estado de la caché y registro')
        report.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        report.clicked.connect(self._save_report)
        header.addWidget(report)

        card.body.addLayout(header)

        self._log_view = QPlainTextEdit()
        self._log_view.setReadOnly(True)
        self._log_view.setMaximumBlockCount(_MAX_LOG_LINES)
        card.add(self._log_view, 1)
        return card

    # Records

    def _forward_record(self, record: SwapRecord) -> None:
        """Receive one record on the swap thread and hand it to Qt."""
        self._bridge.arrived.emit(record)

    def _on_record(self, record: object) -> None:
        timestamp = getattr(record, 'timestamp', time.time())
        target_id = getattr(record, 'target_id', 0)
        replacement_id = getattr(record, 'replacement_id', 0)
        status = getattr(record, 'status', '')
        self._append_row(float(timestamp), int(target_id), int(replacement_id), str(status))
        self._refresh_counters()

    def _append_feed_row(self, record: SwapRecord) -> None:
        self._append_row(
            record.timestamp,
            record.target_id,
            record.replacement_id,
            record.status,
        )

    def _append_row(
        self,
        timestamp: float,
        target_id: int,
        replacement_id: int,
        status: str,
    ) -> None:
        while self._feed.rowCount() >= _MAX_FEED_ROWS:
            self._feed.removeRow(self._feed.rowCount() - 1)
        self._feed.insertRow(0)
        clock = time.strftime('%H:%M:%S', time.localtime(timestamp))
        self._feed.setItem(0, 0, QTableWidgetItem(clock))
        self._feed.setItem(0, 1, QTableWidgetItem(str(target_id)))
        self._feed.setItem(0, 2, QTableWidgetItem(str(replacement_id)))
        self._feed.setItem(0, 3, QTableWidgetItem(_STATUS_WORDS.get(status, status)))
        self._feed_hint.setVisible(False)

    def _refresh_counters(self) -> None:
        self._applied_label.setText(str(self._activity.applied_count))
        self._pending_label.setText(str(self._activity.pending_count))
        self._failed_label.setText(str(self._activity.failed_count))
        if self._config is None:
            self._rules_label.setText('0')
            return
        replacements, removals = self._config.get_all_replacements()
        self._rules_label.setText(str(len(replacements) + len(removals)))

    def refresh(self) -> None:
        """Refresh the counters, for callers outside this page."""
        self._refresh_counters()

    def _reset_counters(self) -> None:
        self._activity.reset('counters cleared from the interface')
        self._feed.setRowCount(0)
        self._feed_hint.setVisible(True)
        self._refresh_counters()

    def _check_cache(self) -> None:
        """Count the entries Roblox has on disk and say what that means."""
        entries = count_cached_entries()
        if not entries:
            self._cache_label.setText(
                'No encuentro la caché de Roblox, o está vacía. Entrá una vez a un juego '
                'con el objeto puesto y volvé a revisar.'
            )
            return
        tail = (
            ' Roblox está abierto: cerralo antes de aplicar, tiene la caché tomada.'
            if is_roblox_running()
            else ' Roblox está cerrado: se puede aplicar.'
        )
        self._cache_label.setText(f'{entries} entradas guardadas en la caché de Roblox.{tail}')

    # Log

    def _matches(self, line: str) -> bool:
        needle = self._log_filter.text().strip().casefold()
        return not needle or needle in line.casefold()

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
            'qué pasó regla por regla.',
        )

    def _drain_log(self) -> None:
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
        """Detach from the activity recorder and stop polling."""
        self._log_timer.stop()
        self._activity.remove_listener(self._forward_record)
