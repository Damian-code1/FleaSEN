"""The activity page: what the swapper wrote, and the rolling log."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Final

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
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
from . import icons
from .glass import Card, Divider, Dot, EmptyState, FlowLayout, Switch, heading, icon_button, muted

if TYPE_CHECKING:
    from ..cache import SwapActivity, SwapRecord
    from ..config import ConfigManager

__all__ = ['ActivityView']

_MAX_FEED_ROWS: Final = 200
_MAX_LOG_LINES: Final = 2000
_NARROW_FROM: Final = 560

_COL_TIME: Final = 0
_COL_TARGET: Final = 1
_COL_REPLACEMENT: Final = 2
_COL_STATUS: Final = 3

_STATUS_WORDS: Final = {
    SwapStatus.APPLIED.value: ('aplicado', 'check', '#4ade80'),
    SwapStatus.ALREADY_APPLIED.value: ('ya estaba', 'check', '#4ade80'),
    SwapStatus.NOT_CACHED.value: ('falta cargarlo en el juego', 'clock', '#fbbf24'),
    SwapStatus.FAILED.value: ('falló', 'alert', '#f87171'),
}


class _RecordBridge(QObject):
    """Carry one record from the swap thread to the interface thread."""

    arrived = pyqtSignal(object)


class _Stat(QWidget):
    """One big number with its caption, as the stats row shows it."""

    def __init__(self, caption: str, tone: str = '', parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 18, 0)
        layout.setSpacing(0)
        self._value = QLabel('0')
        self._value.setObjectName(f'StatBig{tone}')
        caption_label = QLabel(caption)
        caption_label.setObjectName('StatCaption')
        layout.addWidget(self._value)
        layout.addWidget(caption_label)

    def set_value(self, value: int | str) -> None:
        """Replace the number shown."""
        self._value.setText(str(value))

    def value(self) -> str:
        """Return the number currently shown."""
        return self._value.text()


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
        self._narrow = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        self._cards = [
            self._build_stats_card(),
            self._build_feed_card(),
            self._build_log_card(),
        ]
        layout.addWidget(self._cards[0])
        layout.addWidget(self._cards[1], 3)
        layout.addWidget(self._cards[2], 2)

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

    def _build_stats_card(self) -> Card:
        card = Card(tight=True)

        row_host = QWidget()
        row = FlowLayout(row_host, spacing=4, line_spacing=10)
        self._applied_stat = _Stat('ESCRITOS', 'Accent')
        self._pending_stat = _Stat('ESPERANDO', 'Warn')
        self._failed_stat = _Stat('FALLIDOS', 'Danger')
        self._rules_stat = _Stat('REGLAS ACTIVAS')
        for stat in (
            self._applied_stat,
            self._pending_stat,
            self._failed_stat,
            self._rules_stat,
        ):
            row.addWidget(stat)

        self._check_button = icon_button('database', 'Contar lo que Roblox tiene guardado')
        self._check_button.clicked.connect(self._check_cache)
        row.addWidget(self._check_button)

        self._reset_button = icon_button('refresh', 'Reiniciar los contadores y la lista')
        self._reset_button.clicked.connect(self._reset_counters)
        row.addWidget(self._reset_button)
        card.add(row_host)

        card.add(Divider())

        cache_row = QHBoxLayout()
        cache_row.setSpacing(9)
        self._cache_dot = Dot('off', 8)
        cache_row.addWidget(self._cache_dot, 0, Qt.AlignmentFlag.AlignTop)
        self._cache_label = muted('Pulsá el icono de la base de datos para revisar la caché.')
        cache_row.addWidget(self._cache_label, 1)
        card.body.addLayout(cache_row)
        return card

    def _build_feed_card(self) -> Card:
        card = Card()
        header = QHBoxLayout()
        header.addWidget(heading('Cambios escritos', sub=True))
        header.addStretch(1)
        clear = icon_button('cross', 'Limpiar la lista')
        clear.clicked.connect(self._clear_feed)
        header.addWidget(clear)
        card.body.addLayout(header)
        card.add(Divider())

        self._feed = QTableWidget(0, 4)
        self._feed.setHorizontalHeaderLabels(['Hora', 'Puesta', 'Entregada', 'Estado'])
        vertical_header = self._feed.verticalHeader()
        if vertical_header is not None:
            vertical_header.setVisible(False)
            vertical_header.setDefaultSectionSize(34)
        self._feed.setShowGrid(False)
        self._feed.setFrameShape(QFrame.Shape.NoFrame)
        self._feed.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._feed.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._feed.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        feed_header = self._feed.horizontalHeader()
        if feed_header is not None:
            feed_header.setSectionResizeMode(_COL_TIME, QHeaderView.ResizeMode.Fixed)
            feed_header.setSectionResizeMode(_COL_TARGET, QHeaderView.ResizeMode.Stretch)
            feed_header.setSectionResizeMode(_COL_REPLACEMENT, QHeaderView.ResizeMode.Stretch)
            feed_header.setSectionResizeMode(_COL_STATUS, QHeaderView.ResizeMode.Stretch)
            feed_header.setHighlightSections(False)
        self._feed.setColumnWidth(_COL_TIME, 84)
        card.add(self._feed, 1)

        self._feed_empty = EmptyState(
            'activity',
            'Todavía no se escribió nada',
            'Pegá tu cookie en Reemplazos y pulsá «Aplicar»: cada regla aparece acá '
            'con lo que pasó.',
        )
        card.add(self._feed_empty, 1)
        self._feed.setVisible(False)
        return card

    def _build_log_card(self) -> Card:
        card = Card()
        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(heading('Registro', sub=True))
        header.addStretch(1)

        self._log_filter = QLineEdit()
        self._log_filter.setPlaceholderText('Filtrar…')
        self._log_filter.setClearButtonEnabled(True)
        self._log_filter.setFixedWidth(170)
        self._log_filter.textChanged.connect(self._reload_log)
        header.addWidget(self._log_filter)

        self._autoscroll = Switch('Seguir')
        self._autoscroll.setChecked(True)
        self._autoscroll.setToolTip('Mantener la vista pegada a la última línea')
        header.addWidget(self._autoscroll)

        folder = icon_button('folder', 'Abrir la carpeta de registros')
        folder.clicked.connect(lambda: open_folder(LOGS_DIR))
        header.addWidget(folder)

        report = icon_button('layers', 'Guardar un informe de diagnóstico')
        report.clicked.connect(self._save_report)
        header.addWidget(report)

        card.body.addLayout(header)

        self._log_view = QPlainTextEdit()
        self._log_view.setReadOnly(True)
        self._log_view.setMaximumBlockCount(_MAX_LOG_LINES)
        card.add(self._log_view, 1)
        return card

    # Responsive layout

    def apply_layout(self, width: int) -> None:
        """Fit this page to the width it has been given."""
        narrow = width < _NARROW_FROM
        if narrow != self._narrow:
            self._narrow = narrow
            self._feed.setColumnHidden(_COL_TIME, narrow)
            for card in self._cards:
                card.set_compact(narrow)
        self._log_filter.setFixedWidth(min(170, max(110, width // 4)))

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
        self._feed.setItem(0, _COL_TIME, QTableWidgetItem(clock))
        self._feed.setItem(0, _COL_TARGET, QTableWidgetItem(str(target_id)))
        self._feed.setItem(0, _COL_REPLACEMENT, QTableWidgetItem(str(replacement_id)))

        word, glyph, colour = _STATUS_WORDS.get(status, (status, 'clock', '#b4b5bb'))
        status_item = QTableWidgetItem(word)
        status_item.setIcon(icons.icon(glyph, 14, colour))
        self._feed.setItem(0, _COL_STATUS, status_item)

        self._feed.setVisible(True)
        self._feed_empty.setVisible(False)

    def _clear_feed(self) -> None:
        self._feed.setRowCount(0)
        self._feed.setVisible(False)
        self._feed_empty.setVisible(True)

    def _refresh_counters(self) -> None:
        self._applied_stat.set_value(self._activity.applied_count)
        self._pending_stat.set_value(self._activity.pending_count)
        self._failed_stat.set_value(self._activity.failed_count)
        if self._config is None:
            self._rules_stat.set_value(0)
            return
        replacements, removals = self._config.get_all_replacements()
        self._rules_stat.set_value(len(replacements) + len(removals))

    def refresh(self) -> None:
        """Refresh the counters, for callers outside this page."""
        self._refresh_counters()

    def _reset_counters(self) -> None:
        self._activity.reset('counters cleared from the interface')
        self._clear_feed()
        self._refresh_counters()

    def _check_cache(self) -> None:
        """Count the entries Roblox has on disk and say what that means."""
        entries = count_cached_entries()
        if not entries:
            self._cache_dot.set_state('bad')
            self._cache_label.setText(
                'No encuentro la caché de Roblox, o está vacía. Entrá una vez a un juego '
                'con el objeto puesto y volvé a revisar.'
            )
            return
        running = is_roblox_running()
        self._cache_dot.set_state('busy' if running else 'on')
        tail = (
            ' Roblox está abierto: cerralo antes de aplicar, tiene la caché tomada.'
            if running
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
