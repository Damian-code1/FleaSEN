"""The replacement rules page: applying, profiles, the editor and the table."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import TYPE_CHECKING, Final

from PyQt6.QtCore import QObject, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..cache import SwapService, SwapStatus
from ..config import ReplacementRule, is_valid_profile_name, new_rule_id, parse_asset_id
from ..utils import log_buffer
from ..utils.threading import run_in_thread
from . import icons
from .glass import (
    Card,
    Divider,
    Dot,
    EmptyState,
    FlowLayout,
    Switch,
    heading,
    icon_button,
    muted,
)
from .theme import CONTROL_HEIGHT

if TYPE_CHECKING:
    from ..config import ConfigManager

__all__ = ['ReplacerView']

_COL_ENABLED: Final = 0
_COL_LABEL: Final = 1
_COL_TARGET: Final = 2
_COL_REPLACEMENT: Final = 3
_COL_ACTIONS: Final = 4

# Below this page width the table drops its name column and the search box,
# and the cards tighten their padding.
_NARROW_FROM: Final = 560


class _SwapBridge(QObject):
    """Carries a finished swap run back to the Qt thread."""

    done = pyqtSignal(object)
    failed = pyqtSignal(str)


class ReplacerView(QWidget):
    """Edit the local asset swaps of the active profile."""

    rules_changed = pyqtSignal()
    run_finished = pyqtSignal()

    def __init__(self, config: ConfigManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._config = config
        self._swaps = SwapService(config)
        self._bridge = _SwapBridge()
        self._bridge.done.connect(self._on_swap_done)
        self._bridge.failed.connect(self._on_swap_failed)
        self._rules: list[ReplacementRule] = []
        self._editing_id: str | None = None
        self._loading = False
        self._narrow = False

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
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(12)
        scroll.setWidget(body)

        self._cards = [
            self._build_apply_card(),
            self._build_profile_card(),
            self._build_editor_card(),
            self._build_table_card(),
        ]
        for card in self._cards[:-1]:
            layout.addWidget(card)
        self._cards[-1].setMinimumHeight(240)
        layout.addWidget(self._cards[-1], 1)

        self.reload()

    # Construction

    def _build_apply_card(self) -> Card:
        """Build the card that holds the session cookie and the apply button."""
        card = Card(accent=True)
        card.header(
            'Aplicar al Roblox de esta máquina',
            'FleaSEN escribe el objeto nuevo dentro de la caché de Roblox. '
            'Cerrá Roblox antes de aplicar.',
            glyph='database',
        )

        cookie_row = QHBoxLayout()
        cookie_row.setSpacing(8)
        self._cookie_input = QLineEdit()
        self._cookie_input.setEchoMode(QLineEdit.EchoMode.Password)
        self._cookie_input.setPlaceholderText('Pegá acá tu cookie .ROBLOSECURITY')
        self._cookie_input.setClearButtonEnabled(True)
        self._cookie_input.setToolTip(
            'Se guarda sólo en memoria mientras FleaSEN esté abierto: '
            'nunca se escribe en disco ni en el registro'
        )
        self._cookie_input.returnPressed.connect(self._on_cookie_entered)
        cookie_row.addWidget(self._cookie_input, 1)

        use_cookie = QPushButton('Usar cookie')
        use_cookie.setIcon(icons.icon('key', 16, '#d8d9e0'))
        use_cookie.setIconSize(QSize(16, 16))
        use_cookie.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        use_cookie.clicked.connect(self._on_cookie_entered)
        cookie_row.addWidget(use_cookie)
        card.body.addLayout(cookie_row)

        actions_host = QWidget()
        actions = FlowLayout(actions_host)
        self._apply_button = QPushButton('Aplicar reemplazos')
        self._apply_button.setObjectName('Primary')
        self._apply_button.setIcon(icons.icon('play', 15, '#0b0b12'))
        self._apply_button.setIconSize(QSize(15, 15))
        self._apply_button.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._apply_button.clicked.connect(self._on_apply)
        actions.addWidget(self._apply_button)

        self._restore_button = QPushButton('Deshacer todo')
        self._restore_button.setIcon(icons.icon('undo', 16, '#d8d9e0'))
        self._restore_button.setIconSize(QSize(16, 16))
        self._restore_button.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._restore_button.setToolTip('Devuelve cada entrada de la caché a sus bytes originales')
        self._restore_button.clicked.connect(self._on_restore)
        actions.addWidget(self._restore_button)
        card.add(actions_host)

        status_row = QHBoxLayout()
        status_row.setSpacing(9)
        self._apply_dot = Dot('off', 8)
        status_row.addWidget(self._apply_dot, 0, Qt.AlignmentFlag.AlignTop)
        self._apply_status = muted('Sin cookie cargada.')
        self._apply_status.setWordWrap(True)
        status_row.addWidget(self._apply_status, 1)
        card.body.addLayout(status_row)
        return card

    def _build_profile_card(self) -> Card:
        card = Card(tight=True)
        row = QHBoxLayout()
        row.setSpacing(8)

        label = QLabel('Perfil')
        label.setObjectName('SubHeading')
        row.addWidget(label)

        self._profile_combo = QComboBox()
        self._profile_combo.setMinimumWidth(170)
        self._profile_combo.currentTextChanged.connect(self._on_profile_selected)
        row.addWidget(self._profile_combo, 1)

        self._profile_enabled = Switch('Activo')
        self._profile_enabled.setToolTip('Un perfil activo aporta sus reglas al aplicar')
        self._profile_enabled.toggled.connect(self._on_profile_enabled_toggled)
        row.addWidget(self._profile_enabled)

        new_button = icon_button('plus', 'Crear un perfil vacío')
        new_button.clicked.connect(self._create_profile)
        row.addWidget(new_button)

        menu = QMenu(self)
        for text, handler in (
            ('Renombrar…', self._rename_profile),
            ('Duplicar…', self._duplicate_profile),
            ('Importar…', self._import_profile),
            ('Exportar…', self._export_profile),
        ):
            action = menu.addAction(text)
            if action is not None:
                action.triggered.connect(handler)
        menu.addSeparator()
        delete_action = menu.addAction('Eliminar perfil')
        if delete_action is not None:
            delete_action.triggered.connect(self._delete_profile)

        more_button = icon_button('dots', 'Más acciones del perfil')
        more_button.setMenu(menu)
        row.addWidget(more_button)

        card.body.addLayout(row)
        return card

    def _build_editor_card(self) -> Card:
        card = Card()
        card.header(
            'Nueva regla',
            'La ID que ya llevás puesta, y la ID de Roblox que querés ver en su lugar. '
            'Las dos hacen falta: este método escribe los bytes de la segunda encima de '
            'la primera.',
            glyph='plus',
        )

        row_host = QWidget()
        row = FlowLayout(row_host)

        self._label_input = QLineEdit()
        self._label_input.setPlaceholderText('Nombre (opcional)')
        self._label_input.setMinimumWidth(190)
        row.addWidget(self._label_input)

        self._target_input = QLineEdit()
        self._target_input.setPlaceholderText('ID puesta')
        self._target_input.setMinimumWidth(130)
        self._target_input.returnPressed.connect(self._commit_rule)
        row.addWidget(self._target_input)

        arrow = QLabel()
        arrow.setPixmap(icons.pixmap('swap', 17, '#8b8c95'))
        arrow.setFixedSize(22, CONTROL_HEIGHT)
        arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(arrow)

        self._replacement_input = QLineEdit()
        self._replacement_input.setPlaceholderText('ID nueva')
        self._replacement_input.setMinimumWidth(130)
        self._replacement_input.returnPressed.connect(self._commit_rule)
        row.addWidget(self._replacement_input)

        self._commit_button = QPushButton('Añadir')
        self._commit_button.setObjectName('Primary')
        self._commit_button.setIcon(icons.icon('plus', 15, '#0b0b12'))
        self._commit_button.setIconSize(QSize(15, 15))
        self._commit_button.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._commit_button.clicked.connect(self._commit_rule)
        row.addWidget(self._commit_button)

        self._cancel_button = QPushButton('Cancelar')
        self._cancel_button.setObjectName('Ghost')
        self._cancel_button.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._cancel_button.clicked.connect(self._clear_editor)
        self._cancel_button.setVisible(False)
        row.addWidget(self._cancel_button)

        card.add(row_host)

        self._editor_hint = QLabel('')
        self._editor_hint.setObjectName('Faint')
        self._editor_hint.setWordWrap(True)
        card.add(self._editor_hint)
        return card

    def _build_table_card(self) -> Card:
        card = Card()

        header = QHBoxLayout()
        header.setSpacing(8)
        self._table_title = heading('Reglas', sub=True)
        header.addWidget(self._table_title)
        header.addStretch(1)

        self._search_input = QLineEdit()
        self._search_input.setPlaceholderText('Buscar…')
        self._search_input.setClearButtonEnabled(True)
        self._search_input.setFixedWidth(170)
        self._search_input.textChanged.connect(self._apply_filter)
        header.addWidget(self._search_input)

        self._enable_all = icon_button('check', 'Activar todas las reglas')
        self._enable_all.clicked.connect(lambda: self._set_all_enabled(enabled=True))
        header.addWidget(self._enable_all)

        self._disable_all = icon_button('cross', 'Desactivar todas las reglas')
        self._disable_all.clicked.connect(lambda: self._set_all_enabled(enabled=False))
        header.addWidget(self._disable_all)

        self._clear_all = icon_button(
            'trash', 'Borrar todas las reglas del perfil', object_name='Danger', color='#f87171'
        )
        self._clear_all.clicked.connect(self._clear_rules)
        header.addWidget(self._clear_all)

        card.body.addLayout(header)
        card.add(Divider())

        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(['', 'Nombre', 'Puesta', 'Nueva', ''])
        vertical_header = self._table.verticalHeader()
        if vertical_header is not None:
            vertical_header.setVisible(False)
            vertical_header.setDefaultSectionSize(40)
        self._table.setShowGrid(False)
        self._table.setAlternatingRowColors(False)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setFrameShape(QFrame.Shape.NoFrame)
        self._table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._table.cellDoubleClicked.connect(self._on_row_activated)

        table_header = self._table.horizontalHeader()
        if table_header is not None:
            table_header.setSectionResizeMode(_COL_ENABLED, QHeaderView.ResizeMode.Fixed)
            table_header.setSectionResizeMode(_COL_LABEL, QHeaderView.ResizeMode.Stretch)
            table_header.setSectionResizeMode(_COL_TARGET, QHeaderView.ResizeMode.Stretch)
            table_header.setSectionResizeMode(_COL_REPLACEMENT, QHeaderView.ResizeMode.Stretch)
            table_header.setSectionResizeMode(_COL_ACTIONS, QHeaderView.ResizeMode.Fixed)
            table_header.setHighlightSections(False)
        self._table.setColumnWidth(_COL_ENABLED, 56)
        self._table.setColumnWidth(_COL_ACTIONS, 76)

        card.add(self._table, 1)

        self._empty_state = EmptyState(
            'swap',
            'Todavía no hay reglas en este perfil',
            'Poné arriba la ID que llevás puesta y la que querés en su lugar.',
        )
        card.add(self._empty_state, 1)
        return card

    # Responsive layout

    def apply_layout(self, width: int) -> None:
        """Fit this page to the width it has been given."""
        narrow = width < _NARROW_FROM
        if narrow != self._narrow:
            self._narrow = narrow
            self._table.setColumnHidden(_COL_LABEL, narrow)
            self._search_input.setVisible(not narrow)
            for card in self._cards:
                card.set_compact(narrow)
        self._search_input.setFixedWidth(min(170, max(110, width // 4)))

    # Applying

    def apply_now(self) -> None:
        """Start a swap run, as the window's apply button does."""
        self._on_apply()

    def _set_status(self, state: str, text: str) -> None:
        self._apply_dot.set_state(state)
        self._apply_status.setText(text)

    def _on_cookie_entered(self) -> None:
        recognised = self._swaps.set_cookie(self._cookie_input.text())
        self._cookie_input.clear()
        self._cookie_input.setProperty('state', 'ok' if recognised else 'bad')
        style = self._cookie_input.style()
        if style is not None:
            style.unpolish(self._cookie_input)
            style.polish(self._cookie_input)
        self._set_status(
            'on' if recognised else 'bad',
            'Cookie cargada para esta sesión.'
            if recognised
            else 'Eso no parece una cookie .ROBLOSECURITY. Volvé a pegarla entera.',
        )

    def set_roblox_running(self, running: bool) -> None:
        """Lock the write buttons while the Roblox client is open."""
        reason = 'Cerrá Roblox: mientras corre reescribe su propia caché'
        for button, tip in (
            (self._apply_button, 'Escribe los reemplazos del perfil activo en la caché'),
            (self._restore_button, 'Devuelve cada entrada de la caché a sus bytes originales'),
        ):
            button.setEnabled(not running)
            button.setToolTip(reason if running else tip)

    def _on_apply(self) -> None:
        if self._swaps.roblox_is_open():
            self._set_status(
                'bad',
                'Roblox está abierto. El cliente reescribe su caché mientras corre, así que '
                'el cambio se perdería: cerralo, aplicá, y recién ahí abrilo.',
            )
            return
        if not self._swaps.has_cookie:
            self._set_status('bad', 'Pegá tu cookie primero: sin sesión Roblox responde 401.')
            return
        if not self._swaps.cache_available():
            self._set_status('bad', 'No encuentro la caché de Roblox en esta máquina.')
            return

        self._apply_button.setEnabled(False)
        self._set_status('busy', 'Resolviendo ids y escribiendo en la caché…')

        @run_in_thread
        def work() -> None:
            try:
                result = self._swaps.apply_active_profile()
            except Exception as exc:
                self._bridge.failed.emit(f'{type(exc).__name__}: {exc}')
            else:
                self._bridge.done.emit(result)

        work()

    def _on_swap_done(self, result: object) -> None:
        self._apply_button.setEnabled(True)
        outcomes = getattr(result, 'outcomes', ())
        applied = getattr(result, 'applied', 0)
        not_cached = getattr(result, 'not_cached', 0)
        failed = getattr(result, 'failed', 0)
        lines = [
            f'{applied} aplicados · {not_cached} esperando una primera carga · {failed} fallidos'
        ]
        if applied and not failed:
            lines.append('Abrí Roblox ahora. No vuelvas a aplicar con el juego abierto.')
        lines.extend(
            f'{outcome.target_id} → {outcome.replacement_id}: {outcome.detail}'
            for outcome in outcomes
            if outcome.status is not SwapStatus.APPLIED
        )
        state = 'on' if applied and not failed else ('bad' if failed else 'busy')
        self._set_status(state, '\n'.join(lines))
        self.run_finished.emit()

    def _on_swap_failed(self, message: str) -> None:
        self._apply_button.setEnabled(True)
        self._set_status('bad', message)

    def _on_restore(self) -> None:
        if self._swaps.roblox_is_open():
            self._set_status('bad', 'Cerrá Roblox antes de deshacer: tiene la caché abierta.')
            return
        restored = self._swaps.restore()
        self._set_status(
            'on' if restored else 'off',
            f'{restored} entradas devueltas a sus bytes originales.'
            if restored
            else 'No había nada que deshacer.',
        )
        self.run_finished.emit()

    def shutdown(self) -> None:
        """Stop the background watcher before the process exits."""
        self._swaps.stop_watching()

    # Profiles

    def reload(self) -> None:
        """Reload the profile list and the rules of the active profile."""
        self._loading = True
        try:
            names = self._config.profile_names()
            active = self._config.active_profile
            self._profile_combo.clear()
            self._profile_combo.addItems(names)
            if active in names:
                self._profile_combo.setCurrentText(active)
            elif names:
                self._profile_combo.setCurrentIndex(0)
            self._profile_enabled.setChecked(self._config.is_profile_enabled(self.current_profile))
        finally:
            self._loading = False
        self._load_rules()

    @property
    def current_profile(self) -> str:
        """Return the profile currently shown."""
        return self._profile_combo.currentText() or self._config.active_profile

    def _on_profile_selected(self, name: str) -> None:
        if self._loading or not name:
            return
        self._config.active_profile = name
        self._profile_enabled.setChecked(self._config.is_profile_enabled(name))
        self._clear_editor()
        self._load_rules()

    def _on_profile_enabled_toggled(self, enabled: bool) -> None:
        if self._loading:
            return
        self._config.set_profile_enabled(self.current_profile, enabled)
        self.rules_changed.emit()

    def _ask_name(self, title: str, preset: str = '') -> str | None:
        name, accepted = QInputDialog.getText(self, title, 'Nombre del perfil:', text=preset)
        if not accepted:
            return None
        name = name.strip()
        if not is_valid_profile_name(name):
            QMessageBox.warning(self, title, 'Ese nombre no se puede usar como archivo.')
            return None
        return name

    def _create_profile(self) -> None:
        name = self._ask_name('Nuevo perfil')
        if name is None:
            return
        if not self._config.create_profile(name):
            QMessageBox.warning(self, 'Nuevo perfil', 'Ya existe un perfil con ese nombre.')
            return
        self._config.active_profile = name
        self.reload()
        self.rules_changed.emit()

    def _rename_profile(self) -> None:
        current = self.current_profile
        name = self._ask_name('Renombrar perfil', current)
        if name is None or name == current:
            return
        if not self._config.rename_profile(current, name):
            QMessageBox.warning(self, 'Renombrar perfil', 'No se pudo renombrar el perfil.')
            return
        self.reload()
        self.rules_changed.emit()

    def _duplicate_profile(self) -> None:
        current = self.current_profile
        name = self._ask_name('Duplicar perfil', f'{current} copia')
        if name is None:
            return
        if not self._config.duplicate_profile(current, name):
            QMessageBox.warning(self, 'Duplicar perfil', 'No se pudo duplicar el perfil.')
            return
        self._config.active_profile = name
        self.reload()
        self.rules_changed.emit()

    def _delete_profile(self) -> None:
        current = self.current_profile
        answer = QMessageBox.question(
            self,
            'Eliminar perfil',
            f'¿Borrar el perfil «{current}» y todas sus reglas?',
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if not self._config.delete_profile(current):
            QMessageBox.warning(
                self,
                'Eliminar perfil',
                'Tiene que quedar al menos un perfil.',
            )
            return
        self.reload()
        self.rules_changed.emit()

    def _import_profile(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, 'Importar perfil', '', 'Perfiles JSON (*.json)')
        if not path:
            return
        name = self._config.import_profile(Path(path))
        if name is None:
            QMessageBox.warning(self, 'Importar perfil', 'El archivo no contiene reglas válidas.')
            return
        self._config.active_profile = name
        self.reload()
        self.rules_changed.emit()

    def _export_profile(self) -> None:
        current = self.current_profile
        path, _ = QFileDialog.getSaveFileName(
            self, 'Exportar perfil', f'{current}.json', 'Perfiles JSON (*.json)'
        )
        if not path:
            return
        if not self._config.export_profile(current, Path(path)):
            QMessageBox.warning(self, 'Exportar perfil', 'No se pudo escribir el archivo.')

    # Rules

    def _load_rules(self) -> None:
        self._rules = self._config.get_rules(self.current_profile)
        self._rebuild_table()

    def _save_rules(self) -> None:
        self._config.set_rules(self.current_profile, self._rules)
        self._rebuild_table()
        self.rules_changed.emit()

    def _rebuild_table(self) -> None:
        self._table.setRowCount(0)
        for rule in self._rules:
            self._append_row(rule)
        self._refresh_table_title()
        has_rules = bool(self._rules)
        self._table.setVisible(has_rules)
        self._empty_state.setVisible(not has_rules)
        for button in (self._enable_all, self._disable_all, self._clear_all):
            button.setEnabled(has_rules)
        self._apply_filter()

    def _refresh_table_title(self) -> None:
        active = sum(1 for rule in self._rules if rule.enabled)
        self._table_title.setText(f'Reglas · {active}/{len(self._rules)} activas')

    def _append_row(self, rule: ReplacementRule) -> None:
        row = self._table.rowCount()
        self._table.insertRow(row)

        toggle = Switch()
        toggle.setChecked(rule.enabled)
        toggle.setToolTip('Activar o desactivar esta regla')
        toggle.toggled.connect(lambda checked, rule_id=rule.rule_id: self._toggle(rule_id, checked))
        holder = QWidget()
        holder_layout = QHBoxLayout(holder)
        holder_layout.setContentsMargins(0, 0, 0, 0)
        holder_layout.addWidget(toggle, 0, Qt.AlignmentFlag.AlignCenter)
        self._table.setCellWidget(row, _COL_ENABLED, holder)

        label_item = QTableWidgetItem(rule.label or '—')
        label_item.setData(Qt.ItemDataRole.UserRole, rule.rule_id)
        self._table.setItem(row, _COL_LABEL, label_item)

        self._table.setItem(row, _COL_TARGET, QTableWidgetItem(str(rule.target_id)))

        replacement_text = 'sin objeto' if rule.removes else str(rule.replacement_id)
        replacement_item = QTableWidgetItem(replacement_text)
        if rule.removes:
            replacement_item.setIcon(icons.icon('alert', 14, '#fbbf24'))
            replacement_item.setToolTip(
                'Esta regla viene de una versión anterior: escribir en la caché '
                'cambia un objeto por otro, no lo quita. Editala y poné una ID nueva.'
            )
        self._table.setItem(row, _COL_REPLACEMENT, replacement_item)

        actions = QWidget()
        actions_layout = QHBoxLayout(actions)
        actions_layout.setContentsMargins(0, 2, 6, 2)
        actions_layout.setSpacing(4)
        actions_layout.addStretch(1)

        edit_button = icon_button(
            'pencil', 'Editar la regla', size=28, glyph=15, object_name='RowAction'
        )
        edit_button.clicked.connect(lambda _=False, rule_id=rule.rule_id: self._start_edit(rule_id))
        actions_layout.addWidget(edit_button)

        delete_button = icon_button(
            'trash',
            'Borrar la regla',
            size=28,
            glyph=15,
            object_name='RowDelete',
            color='#f87171',
        )
        delete_button.clicked.connect(lambda _=False, rule_id=rule.rule_id: self._delete(rule_id))
        actions_layout.addWidget(delete_button)

        self._table.setCellWidget(row, _COL_ACTIONS, actions)

    def _apply_filter(self) -> None:
        needle = self._search_input.text().strip().casefold()
        for row, rule in enumerate(self._rules):
            if not needle:
                self._table.setRowHidden(row, False)
                continue
            haystack = f'{rule.label} {rule.target_id} {rule.replacement_id}'.casefold()
            self._table.setRowHidden(row, needle not in haystack)

    def _index_of(self, rule_id: str) -> int:
        for index, rule in enumerate(self._rules):
            if rule.rule_id == rule_id:
                return index
        return -1

    def _toggle(self, rule_id: str, enabled: bool) -> None:
        index = self._index_of(rule_id)
        if index < 0 or self._rules[index].enabled == enabled:
            return
        self._rules[index] = dataclasses.replace(self._rules[index], enabled=enabled)
        self._config.set_rules(self.current_profile, self._rules)
        self._refresh_table_title()
        self.rules_changed.emit()

    def _delete(self, rule_id: str) -> None:
        index = self._index_of(rule_id)
        if index < 0:
            return
        if self._editing_id == rule_id:
            self._clear_editor()
        del self._rules[index]
        self._save_rules()

    def _clear_rules(self) -> None:
        if not self._rules:
            return
        answer = QMessageBox.question(
            self,
            'Vaciar perfil',
            f'¿Borrar las {len(self._rules)} reglas de «{self.current_profile}»?',
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._rules = []
        self._clear_editor()
        self._save_rules()

    def _set_all_enabled(self, *, enabled: bool) -> None:
        if not self._rules:
            return
        self._rules = [dataclasses.replace(rule, enabled=enabled) for rule in self._rules]
        self._save_rules()

    def _on_row_activated(self, row: int, _column: int) -> None:
        item = self._table.item(row, _COL_LABEL)
        if item is None:
            return
        rule_id = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(rule_id, str):
            self._start_edit(rule_id)

    def _start_edit(self, rule_id: str) -> None:
        index = self._index_of(rule_id)
        if index < 0:
            return
        rule = self._rules[index]
        self._editing_id = rule_id
        self._label_input.setText(rule.label)
        self._target_input.setText(str(rule.target_id))
        self._replacement_input.setText('' if rule.removes else str(rule.replacement_id))
        self._commit_button.setText('Guardar')
        self._commit_button.setIcon(icons.icon('check', 15, '#0b0b12'))
        self._cancel_button.setVisible(True)
        self._editor_hint.setText('Editando una regla existente.')
        self._target_input.setFocus()

    def _clear_editor(self) -> None:
        self._editing_id = None
        self._label_input.clear()
        self._target_input.clear()
        self._replacement_input.clear()
        self._commit_button.setText('Añadir')
        self._commit_button.setIcon(icons.icon('plus', 15, '#0b0b12'))
        self._cancel_button.setVisible(False)
        self._editor_hint.clear()

    def _commit_rule(self) -> None:
        target = parse_asset_id(self._target_input.text())
        if target is None:
            self._editor_hint.setText('La ID puesta tiene que ser un número de objeto válido.')
            self._target_input.setFocus()
            return

        replacement = parse_asset_id(self._replacement_input.text())
        if replacement is None:
            self._editor_hint.setText('La ID nueva tiene que ser un número de objeto válido.')
            self._replacement_input.setFocus()
            return

        if replacement == target:
            self._editor_hint.setText('Las dos IDs son la misma; no habría nada que cambiar.')
            return

        clash = next(
            (
                rule
                for rule in self._rules
                if rule.target_id == target and rule.rule_id != self._editing_id
            ),
            None,
        )
        if clash is not None:
            self._editor_hint.setText(f'Ya hay una regla para la ID {target}.')
            return

        label = self._label_input.text().strip()
        if self._editing_id is None:
            rule = ReplacementRule(
                rule_id=new_rule_id(),
                label=label,
                target_id=target,
                replacement_id=replacement,
            )
            self._rules.append(rule)
            log_buffer.log('Replacer', f'Rule added: {target} -> {replacement}')
        else:
            index = self._index_of(self._editing_id)
            if index < 0:
                self._clear_editor()
                return
            self._rules[index] = dataclasses.replace(
                self._rules[index],
                label=label,
                target_id=target,
                replacement_id=replacement,
            )
            log_buffer.log('Replacer', f'Rule updated: {target} -> {replacement}')

        self._clear_editor()
        self._save_rules()
