"""Frameless glass window chrome and the widgets built on it."""

from __future__ import annotations

import contextlib
import ctypes
import sys
from ctypes import wintypes
from typing import TYPE_CHECKING, Final, cast

from PyQt6.QtCore import (
    QByteArray,
    QEasingCurve,
    QPoint,
    QRect,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QCursor, QFontMetrics, QIcon, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import icons
from .backdrop import Backdrop
from .theme import CONTROL_HEIGHT, reduced_motion, runtime_accent

if TYPE_CHECKING:
    from PyQt6 import sip
    from PyQt6.QtGui import QMouseEvent, QPaintEvent, QResizeEvent, QShowEvent

__all__ = [
    'Card',
    'Divider',
    'Dot',
    'EmptyState',
    'FlowLayout',
    'GlassWindow',
    'StatusChip',
    'StatusPill',
    'Switch',
    'TitleBar',
    'apply_rounded_corners',
    'apply_window_blur',
    'faint',
    'heading',
    'icon_button',
    'muted',
    'separator',
]

_ACCENT_DISABLED: Final = 0
_ACCENT_ENABLE_BLURBEHIND: Final = 3
_ACCENT_ENABLE_ACRYLICBLURBEHIND: Final = 4
_WCA_ACCENT_POLICY: Final = 19
_DWMWA_WINDOW_CORNER_PREFERENCE: Final = 33
_DWMWCP_ROUND: Final = 2
_WINDOWS_11_BUILD: Final = 22000

# The window paints its own border inside this margin, and the same ring is
# what Windows is told to treat as the resize grip.
_RESIZE_MARGIN: Final = 7

_WM_NCHITTEST: Final = 0x0084
_HT_CLIENT: Final = 1
_HT_LEFT: Final = 10
_HT_RIGHT: Final = 11
_HT_TOP: Final = 12
_HT_TOPLEFT: Final = 13
_HT_TOPRIGHT: Final = 14
_HT_BOTTOM: Final = 15
_HT_BOTTOMLEFT: Final = 16
_HT_BOTTOMRIGHT: Final = 17

_STATE_COLORS: Final = {
    'on': '#4ade80',
    'busy': '#fbbf24',
    'bad': '#f87171',
    'off': '#7c7d84',
}


class _AccentPolicy(ctypes.Structure):
    _fields_ = (
        ('AccentState', ctypes.c_int),
        ('AccentFlags', ctypes.c_int),
        ('GradientColor', ctypes.c_uint),
        ('AnimationId', ctypes.c_int),
    )


class _WindowCompositionAttributeData(ctypes.Structure):
    _fields_ = (
        ('Attribute', ctypes.c_int),
        ('Data', ctypes.POINTER(_AccentPolicy)),
        ('SizeOfData', ctypes.c_size_t),
    )


class _MSG(ctypes.Structure):
    _fields_ = (
        ('hWnd', wintypes.HWND),
        ('message', wintypes.UINT),
        ('wParam', wintypes.WPARAM),
        ('lParam', wintypes.LPARAM),
        ('time', wintypes.DWORD),
        ('pt_x', ctypes.c_long),
        ('pt_y', ctypes.c_long),
    )


def _is_windows_11() -> bool:
    return sys.platform == 'win32' and sys.getwindowsversion().build >= _WINDOWS_11_BUILD


def apply_window_blur(
    widget: QWidget, tint: tuple[int, int, int, int], *, enabled: bool = True
) -> bool:
    """Enable the Windows blur or acrylic backdrop behind *widget*.

    Parameters
    ----------
    widget
        A window whose native handle already exists.
    tint
        ``(alpha, blue, green, red)`` - the byte order the API expects.
    enabled
        When false the backdrop is removed instead of applied.

    Returns
    -------
    bool
        Whether the platform accepted the request.
    """
    if sys.platform != 'win32':
        return False
    handle = int(widget.winId())
    if not handle:
        return False

    alpha, blue, green, red = tint
    if not enabled:
        state = _ACCENT_DISABLED
    elif _is_windows_11():
        state = _ACCENT_ENABLE_ACRYLICBLURBEHIND
    else:
        # Acrylic makes window dragging stutter badly on Windows 10, so that
        # build gets the cheaper blur instead.
        state = _ACCENT_ENABLE_BLURBEHIND

    accent = _AccentPolicy()
    accent.AccentState = state
    accent.AccentFlags = 2
    accent.GradientColor = (alpha << 24) | (blue << 16) | (green << 8) | red
    accent.AnimationId = 0

    data = _WindowCompositionAttributeData()
    data.Attribute = _WCA_ACCENT_POLICY
    data.SizeOfData = ctypes.sizeof(accent)
    data.Data = ctypes.pointer(accent)

    try:
        set_attribute = ctypes.windll.user32.SetWindowCompositionAttribute
    except AttributeError, OSError:
        return False
    set_attribute.argtypes = (wintypes.HWND, ctypes.POINTER(_WindowCompositionAttributeData))
    set_attribute.restype = ctypes.c_int
    return bool(set_attribute(wintypes.HWND(handle), ctypes.byref(data)))


def apply_rounded_corners(widget: QWidget) -> None:
    """Ask Windows 11 to round the native corners of *widget*."""
    if not _is_windows_11():
        return
    handle = int(widget.winId())
    if not handle:
        return
    preference = ctypes.c_int(_DWMWCP_ROUND)
    with contextlib.suppress(AttributeError, OSError):
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(handle),
            ctypes.c_int(_DWMWA_WINDOW_CORNER_PREFERENCE),
            ctypes.byref(preference),
            ctypes.sizeof(preference),
        )


# Labels and small parts


def heading(text: str, *, sub: bool = False) -> QLabel:
    """Return a heading label."""
    label = QLabel(text)
    label.setObjectName('SubHeading' if sub else 'Heading')
    return label


def muted(text: str) -> QLabel:
    """Return a de-emphasised label."""
    label = QLabel(text)
    label.setObjectName('Muted')
    label.setWordWrap(True)
    return label


def faint(text: str) -> QLabel:
    """Return a small, quiet label for hints under a control."""
    label = QLabel(text)
    label.setObjectName('Faint')
    label.setWordWrap(True)
    return label


class Divider(QFrame):
    """A hairline rule that follows the theme."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName('Divider')
        self.setFixedHeight(1)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)


def separator() -> QFrame:
    """Return a thin horizontal rule."""
    return Divider()


def icon_button(
    name: str,
    tooltip: str,
    *,
    size: int = CONTROL_HEIGHT,
    glyph: int = 17,
    object_name: str = 'IconButton',
    color: str = '#d8d9e0',
) -> QPushButton:
    """Return a square button carrying the painted icon *name*."""
    button = QPushButton()
    button.setObjectName(object_name)
    button.setIcon(icons.icon(name, glyph, color))
    button.setIconSize(QSize(glyph, glyph))
    button.setFixedSize(size, size)
    button.setToolTip(tooltip)
    button.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
    return button


class Dot(QWidget):
    """A small painted status dot with a soft halo."""

    def __init__(
        self,
        state: str = 'off',
        diameter: int = 9,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._state = state
        self._diameter = diameter
        self.setFixedSize(diameter + 6, diameter + 6)

    def set_state(self, state: str) -> None:
        """Set the dot to ``on``, ``busy``, ``bad`` or ``off``."""
        if state != self._state:
            self._state = state
            self.update()

    def paintEvent(self, a0: QPaintEvent | None) -> None:  # noqa: N802 - Qt override
        del a0
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = QColor(_STATE_COLORS.get(self._state, _STATE_COLORS['off']))
        halo = QColor(color)
        halo.setAlpha(50)
        centre = QRectF(self.rect()).center()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(centre, (self._diameter + 5) / 2, (self._diameter + 5) / 2)
        painter.setBrush(color)
        painter.drawEllipse(centre, self._diameter / 2, self._diameter / 2)
        painter.end()


class Switch(QCheckBox):
    """A painted pill toggle that behaves exactly like a checkbox."""

    _TRACK_WIDTH: Final = 42
    _TRACK_HEIGHT: Final = 22
    _GAP: Final = 10

    def __init__(self, text: str = '', parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._progress = 1.0 if self.isChecked() else 0.0
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(130)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._on_animation_value)
        self.toggled.connect(self._on_toggled)

    # Geometry

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        metrics = QFontMetrics(self.font())
        width = self._TRACK_WIDTH
        if self.text():
            width += self._GAP + metrics.horizontalAdvance(self.text())
        return QSize(width, max(self._TRACK_HEIGHT + 4, metrics.height() + 6))

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(self._TRACK_WIDTH, self._TRACK_HEIGHT + 4)

    def hitButton(self, pos: QPoint) -> bool:  # noqa: N802 - Qt override
        return self.rect().contains(pos)

    # Animation

    def _on_toggled(self, checked: bool) -> None:
        target = 1.0 if checked else 0.0
        if reduced_motion():
            self._progress = target
            self.update()
            return
        self._animation.stop()
        self._animation.setStartValue(self._progress)
        self._animation.setEndValue(target)
        self._animation.start()

    def _on_animation_value(self, value: object) -> None:
        if isinstance(value, (int, float)):
            self._progress = float(value)
            self.update()

    # Painting

    def paintEvent(self, a0: QPaintEvent | None) -> None:  # noqa: N802 - Qt override
        del a0
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        accent = runtime_accent()
        enabled = self.isEnabled()

        top = (self.height() - self._TRACK_HEIGHT) / 2
        track = QRectF(0.0, top, float(self._TRACK_WIDTH), float(self._TRACK_HEIGHT))
        radius = self._TRACK_HEIGHT / 2

        off_fill = QColor(255, 255, 255, 28 if enabled else 16)
        on_fill = QColor(accent.primary)
        if not enabled:
            on_fill.setAlpha(110)
        fill = QColor(
            round(off_fill.red() + (on_fill.red() - off_fill.red()) * self._progress),
            round(off_fill.green() + (on_fill.green() - off_fill.green()) * self._progress),
            round(off_fill.blue() + (on_fill.blue() - off_fill.blue()) * self._progress),
            round(off_fill.alpha() + (on_fill.alpha() - off_fill.alpha()) * self._progress),
        )

        painter.setPen(QPen(QColor(255, 255, 255, 40), 1))
        painter.setBrush(fill)
        painter.drawRoundedRect(track.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)

        if self.hasFocus():
            focus = QColor(accent.primary)
            focus.setAlpha(150)
            painter.setPen(QPen(focus, 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(track.adjusted(-2, -2, 2, 2), radius + 2, radius + 2)

        knob_radius = (self._TRACK_HEIGHT - 6) / 2
        travel = self._TRACK_WIDTH - self._TRACK_HEIGHT
        centre_x = radius + travel * self._progress
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 255 if enabled else 140))
        painter.drawEllipse(
            QRectF(centre_x - knob_radius, top + 3.0, knob_radius * 2, knob_radius * 2)
        )

        if self.text():
            painter.setPen(QColor('#f6f6f8' if enabled else '#6f7078'))
            painter.setFont(self.font())
            text_rect = QRectF(
                float(self._TRACK_WIDTH + self._GAP),
                0.0,
                float(self.width() - self._TRACK_WIDTH - self._GAP),
                float(self.height()),
            )
            painter.drawText(
                text_rect,
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                self.text(),
            )
        painter.end()


class FlowLayout(QLayout):
    """A row layout that wraps onto the next line when it runs out of width."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        spacing: int = 8,
        line_spacing: int = 8,
    ) -> None:
        super().__init__(parent)
        self._entries: list[QLayoutItem] = []
        self._gap = spacing
        self._line_gap = line_spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, a0: QLayoutItem | None) -> None:  # noqa: N802 - Qt override
        if a0 is not None:
            self._entries.append(a0)

    def count(self) -> int:
        """Return how many items the layout holds."""
        return len(self._entries)

    def itemAt(self, index: int) -> QLayoutItem | None:  # noqa: N802 - Qt override
        if 0 <= index < len(self._entries):
            return self._entries[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:  # noqa: N802 - Qt override
        if 0 <= index < len(self._entries):
            return self._entries.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802 - Qt override
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt override
        return True

    def heightForWidth(self, a0: int) -> int:  # noqa: N802 - Qt override
        return self._arrange(QRect(0, 0, a0, 0), apply_geometry=False)

    def setGeometry(self, a0: QRect) -> None:  # noqa: N802 - Qt override
        super().setGeometry(a0)
        self._arrange(a0, apply_geometry=True)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802 - Qt override
        size = QSize(0, 0)
        for entry in self._entries:
            size = size.expandedTo(entry.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(
            margins.left() + margins.right(),
            margins.top() + margins.bottom(),
        )

    def _arrange(self, rect: QRect, *, apply_geometry: bool) -> int:
        margins = self.contentsMargins()
        x = rect.x() + margins.left()
        y = rect.y() + margins.top()
        right = rect.right() - margins.right()
        line_height = 0

        for entry in self._entries:
            hint = entry.sizeHint()
            next_x = x + hint.width()
            if next_x > right and line_height > 0:
                x = rect.x() + margins.left()
                y += line_height + self._line_gap
                next_x = x + hint.width()
                line_height = 0
            if apply_geometry:
                entry.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x + self._gap
            line_height = max(line_height, hint.height())

        return y + line_height - rect.y() + margins.bottom()


class Card(QFrame):
    """A frosted panel that groups related controls."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        tight: bool = False,
        accent: bool = False,
    ) -> None:
        super().__init__(parent)
        if accent:
            self.setObjectName('CardAccent')
        else:
            self.setObjectName('CardTight' if tight else 'Card')
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(16, 14, 16, 14)
        self.body.setSpacing(10)

    def add(self, widget: QWidget, stretch: int = 0) -> None:
        """Add *widget* to the card body."""
        self.body.addWidget(widget, stretch)

    def header(self, title: str, subtitle: str = '', *, glyph: str = '') -> QHBoxLayout:
        """Add a title row to the card and return it, for trailing widgets."""
        row = QHBoxLayout()
        row.setSpacing(10)
        if glyph:
            badge = QLabel()
            badge.setPixmap(icons.pixmap(glyph, 17, runtime_accent().primary))
            badge.setFixedWidth(20)
            row.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(heading(title, sub=True))
        if subtitle:
            text.addWidget(muted(subtitle))
        row.addLayout(text, 1)
        self.body.addLayout(row)
        return row

    def set_compact(self, compact: bool) -> None:
        """Tighten the card's padding when the window is small."""
        if compact:
            self.body.setContentsMargins(12, 11, 12, 11)
            self.body.setSpacing(8)
        else:
            self.body.setContentsMargins(16, 14, 16, 14)
            self.body.setSpacing(10)


class EmptyState(QWidget):
    """What a card shows while it has nothing to list."""

    def __init__(
        self,
        glyph: str,
        title: str,
        body: str = '',
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 22, 16, 22)
        layout.setSpacing(6)

        badge = QLabel()
        badge.setPixmap(icons.pixmap(glyph, 30, '#5d5e68'))
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(badge)

        self._title = QLabel(title)
        self._title.setObjectName('EmptyTitle')
        self._title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title.setWordWrap(True)
        layout.addWidget(self._title)

        self._body = QLabel(body)
        self._body.setObjectName('EmptyBody')
        self._body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._body.setWordWrap(True)
        self._body.setVisible(bool(body))
        layout.addWidget(self._body)

    def set_text(self, title: str, body: str = '') -> None:
        """Replace the wording shown in the empty state."""
        self._title.setText(title)
        self._body.setText(body)
        self._body.setVisible(bool(body))


class StatusPill(QWidget):
    """A small rounded indicator showing how the replacer stands."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName('StatusPill')
        self.setFixedHeight(28)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 0, 13, 0)
        layout.setSpacing(7)
        self._dot = Dot('off', 8)
        self._text = QLabel('Sin aplicar')
        self._text.setObjectName('StatusText')
        layout.addWidget(self._dot)
        layout.addWidget(self._text)

    def set_state(self, state: str, text: str) -> None:
        """Set the pill to ``on``, ``busy``, ``bad`` or ``off`` with *text*."""
        self._dot.set_state(state)
        self._text.setText(text)
        self.setToolTip(text)


class StatusChip(QWidget):
    """The footer chip that says what Roblox is doing right now."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName('StatusChip')
        self._compact = False

        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(11, 9, 11, 9)
        self._layout.setSpacing(9)

        self._dot = Dot('off', 9)
        self._layout.addWidget(self._dot, 0, Qt.AlignmentFlag.AlignTop)

        self._text_column = QVBoxLayout()
        self._text_column.setSpacing(1)
        self._title = QLabel('Roblox cerrado')
        self._title.setObjectName('StatusText')
        self._subtitle = QLabel('listo para aplicar')
        self._subtitle.setObjectName('StatusSub')
        self._subtitle.setWordWrap(True)
        self._text_column.addWidget(self._title)
        self._text_column.addWidget(self._subtitle)
        self._layout.addLayout(self._text_column, 1)

    def set_state(self, state: str, title: str, subtitle: str) -> None:
        """Update the dot, the headline and the line under it."""
        self._dot.set_state(state)
        self._title.setText(title)
        self._subtitle.setText(subtitle)
        self.setToolTip(f'{title} — {subtitle}')

    def set_compact(self, compact: bool) -> None:
        """Collapse the chip to its dot when the rail is narrow."""
        if compact == self._compact:
            return
        self._compact = compact
        self._title.setVisible(not compact)
        self._subtitle.setVisible(not compact)
        if compact:
            self._layout.setContentsMargins(0, 8, 0, 8)
            self._layout.setAlignment(self._dot, Qt.AlignmentFlag.AlignCenter)
        else:
            self._layout.setContentsMargins(11, 9, 11, 9)
            self._layout.setAlignment(self._dot, Qt.AlignmentFlag.AlignTop)


class TitleBar(QWidget):
    """Draggable title bar with the window buttons."""

    minimize_requested = pyqtSignal()
    close_requested = pyqtSignal()
    maximize_requested = pyqtSignal()

    def __init__(
        self,
        title: str,
        *,
        icon: QIcon | None = None,
        hint: str = '',
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName('TitleBar')
        self.setFixedHeight(44)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 5, 8, 5)
        layout.setSpacing(9)

        if icon is not None:
            badge = QLabel()
            badge.setPixmap(icon.pixmap(QSize(18, 18)))
            layout.addWidget(badge)

        self._title_label = QLabel(title)
        self._title_label.setObjectName('TitleText')
        layout.addWidget(self._title_label)

        self._hint_label = QLabel(hint)
        self._hint_label.setObjectName('TitleHint')
        self._hint_label.setVisible(bool(hint))
        layout.addWidget(self._hint_label)

        layout.addStretch(1)
        self.extra = QHBoxLayout()
        self.extra.setSpacing(8)
        layout.addLayout(self.extra)

        self._minimize = icon_button(
            'minimize',
            'Minimizar',
            size=34,
            glyph=15,
            object_name='WindowButton',
            color='#b4b5bb',
        )
        self._minimize.clicked.connect(self.minimize_requested.emit)
        layout.addWidget(self._minimize)

        self._maximize = icon_button(
            'maximize',
            'Maximizar',
            size=34,
            glyph=14,
            object_name='WindowButton',
            color='#b4b5bb',
        )
        self._maximize.clicked.connect(self.maximize_requested.emit)
        layout.addWidget(self._maximize)

        self._close = icon_button(
            'cross',
            'Cerrar',
            size=34,
            glyph=15,
            object_name='CloseButton',
            color='#b4b5bb',
        )
        self._close.clicked.connect(self.close_requested.emit)
        layout.addWidget(self._close)

        self._drag_origin: QPoint | None = None

    def add_widget(self, widget: QWidget) -> None:
        """Place *widget* just left of the window buttons."""
        self.extra.addWidget(widget)

    def set_hint_visible(self, visible: bool) -> None:
        """Show or hide the tagline next to the application name."""
        self._hint_label.setVisible(visible and bool(self._hint_label.text()))

    def set_maximized(self, maximized: bool) -> None:
        """Swap the maximise button's icon for the restore one."""
        self._maximize.setIcon(icons.icon('restore' if maximized else 'maximize', 14, '#b4b5bb'))
        self._maximize.setToolTip('Restaurar' if maximized else 'Maximizar')

    def mousePressEvent(self, a0: QMouseEvent | None) -> None:  # noqa: N802 - Qt override
        if a0 is not None and a0.button() == Qt.MouseButton.LeftButton:
            window = self.window()
            handle = window.windowHandle() if window is not None else None
            if handle is not None and handle.startSystemMove():
                self._drag_origin = None
                a0.accept()
                return
            self._drag_origin = a0.globalPosition().toPoint()
        super().mousePressEvent(a0)

    def mouseMoveEvent(self, a0: QMouseEvent | None) -> None:  # noqa: N802 - Qt override
        window = self.window()
        if a0 is not None and self._drag_origin is not None and window is not None:
            current = a0.globalPosition().toPoint()
            delta = current - self._drag_origin
            if delta.manhattanLength():
                window.move(window.pos() + delta)
                self._drag_origin = current
        super().mouseMoveEvent(a0)

    def mouseReleaseEvent(self, a0: QMouseEvent | None) -> None:  # noqa: N802 - Qt override
        self._drag_origin = None
        super().mouseReleaseEvent(a0)

    def mouseDoubleClickEvent(self, a0: QMouseEvent | None) -> None:  # noqa: N802 - Qt override
        if a0 is not None and a0.button() == Qt.MouseButton.LeftButton:
            self.maximize_requested.emit()
        super().mouseDoubleClickEvent(a0)


class GlassWindow(QWidget):
    """A frameless, blurred, resizable window.

    Subclasses add their content to :attr:`content` and call
    :meth:`refresh_glass` whenever the accent or opacity settings change.

    Resizing is handed to Windows through ``WM_NCHITTEST``, so the edges
    behave like any other window: native cursors, snapping and
    double-click-to-fill included. The Qt-level fallback under it is what
    runs where that message never arrives.
    """

    def __init__(
        self,
        *,
        tint: tuple[int, int, int, int],
        blur: bool = True,
        resizable: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName('GlassRoot')
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowMinimizeButtonHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)

        self._tint = tint
        self._blur = blur
        self._resizable = resizable
        self._resize_edges = Qt.Edge(0)
        self._resize_origin: QPoint | None = None
        self._resize_geometry = QRect()

        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(
            _RESIZE_MARGIN, _RESIZE_MARGIN, _RESIZE_MARGIN, _RESIZE_MARGIN
        )
        self._outer.setSpacing(0)

        self.frame = QWidget(self)
        self.frame.setObjectName('GlassFrame')
        self.frame.setMouseTracking(True)
        self.frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._outer.addWidget(self.frame)

        # Painted behind every page: the picture, its veil and the snow.
        self.backdrop = Backdrop(self.frame)
        self.backdrop.setGeometry(self.frame.rect())
        self.backdrop.lower()

        self.content = QVBoxLayout(self.frame)
        self.content.setContentsMargins(0, 0, 0, 0)
        self.content.setSpacing(0)

    # Glass

    def showEvent(self, a0: QShowEvent | None) -> None:  # noqa: N802 - Qt override
        super().showEvent(a0)
        self.refresh_glass(self._tint, blur=self._blur)
        apply_rounded_corners(self)

    def resizeEvent(self, a0: QResizeEvent | None) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(a0)
        self.backdrop.setGeometry(self.frame.rect())

    def refresh_glass(self, tint: tuple[int, int, int, int], *, blur: bool) -> None:
        """Reapply the backdrop with a new tint, or turn it off."""
        self._tint = tint
        self._blur = blur
        apply_window_blur(self, tint, enabled=blur)

    def paintEvent(self, a0: QPaintEvent | None) -> None:  # noqa: N802 - Qt override
        """Draw a soft outline so the window edge reads against any desktop."""
        del a0
        if self.isMaximized():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = QPainterPath()
        rect = self.rect().adjusted(
            _RESIZE_MARGIN, _RESIZE_MARGIN, -_RESIZE_MARGIN, -_RESIZE_MARGIN
        )
        path.addRoundedRect(
            float(rect.x()), float(rect.y()), float(rect.width()), float(rect.height()), 16.0, 16.0
        )
        painter.setPen(QPen(QColor(255, 255, 255, 24), 1))
        painter.drawPath(path)
        painter.end()

    # Resizing

    def nativeEvent(  # noqa: N802 - Qt override
        self,
        eventType: QByteArray | bytes | bytearray | memoryview,  # noqa: N803 - Qt override
        message: sip.voidptr | None,
    ) -> tuple[bool, sip.voidptr]:
        """Let Windows resize the window from its border, as it would any other.

        PyQt writes the second element of the result straight into the
        message's ``LRESULT``, so it has to be an integer: handing back
        ``None`` crashes the process.
        """
        # Zero is the LRESULT Qt uses for a message it did not consume.
        unhandled: tuple[bool, sip.voidptr] = (False, cast('sip.voidptr', 0))
        if (
            sys.platform != 'win32'
            or not self._resizable
            or self.isMaximized()
            or eventType != b'windows_generic_MSG'
            or message is None
        ):
            return unhandled

        try:
            msg = ctypes.cast(int(message), ctypes.POINTER(_MSG)).contents
        except TypeError, ValueError:
            return unhandled
        if msg.message != _WM_NCHITTEST:
            return unhandled

        raw = int(msg.lParam)
        screen_x = ctypes.c_short(raw & 0xFFFF).value
        screen_y = ctypes.c_short((raw >> 16) & 0xFFFF).value
        ratio = self.devicePixelRatioF() or 1.0
        local = self.mapFromGlobal(QPoint(round(screen_x / ratio), round(screen_y / ratio)))
        hit = {
            Qt.Edge.LeftEdge | Qt.Edge.TopEdge: _HT_TOPLEFT,
            Qt.Edge.RightEdge | Qt.Edge.TopEdge: _HT_TOPRIGHT,
            Qt.Edge.LeftEdge | Qt.Edge.BottomEdge: _HT_BOTTOMLEFT,
            Qt.Edge.RightEdge | Qt.Edge.BottomEdge: _HT_BOTTOMRIGHT,
            Qt.Edge.LeftEdge: _HT_LEFT,
            Qt.Edge.RightEdge: _HT_RIGHT,
            Qt.Edge.TopEdge: _HT_TOP,
            Qt.Edge.BottomEdge: _HT_BOTTOM,
        }.get(self._edges_at(local), _HT_CLIENT)
        if hit == _HT_CLIENT:
            return unhandled
        # PyQt types the result as a pointer; Windows reads it as the hit code.
        return True, cast('sip.voidptr', hit)

    @staticmethod
    def _edge_for(offset: int, extent: int, grip: int, low: Qt.Edge, high: Qt.Edge) -> Qt.Edge:
        """Return which edge *offset* falls on along one axis, if any."""
        if offset <= grip:
            return low
        if offset >= extent - grip:
            return high
        return Qt.Edge(0)

    def _edges_at(self, position: QPoint) -> Qt.Edge:
        if not self._resizable or self.isMaximized():
            return Qt.Edge(0)
        rect = self.rect()
        grip = _RESIZE_MARGIN + 2
        corner = grip * 3
        horizontal = self._edge_for(
            position.x(), rect.width(), grip, Qt.Edge.LeftEdge, Qt.Edge.RightEdge
        )
        vertical = self._edge_for(
            position.y(), rect.height(), grip, Qt.Edge.TopEdge, Qt.Edge.BottomEdge
        )
        # Widen the corners so they are easy to grab.
        if horizontal and not vertical:
            vertical = self._edge_for(
                position.y(), rect.height(), corner, Qt.Edge.TopEdge, Qt.Edge.BottomEdge
            )
        elif vertical and not horizontal:
            horizontal = self._edge_for(
                position.x(), rect.width(), corner, Qt.Edge.LeftEdge, Qt.Edge.RightEdge
            )
        return horizontal | vertical

    @staticmethod
    def _cursor_for(edges: Qt.Edge) -> Qt.CursorShape:
        left = bool(edges & Qt.Edge.LeftEdge)
        right = bool(edges & Qt.Edge.RightEdge)
        top = bool(edges & Qt.Edge.TopEdge)
        bottom = bool(edges & Qt.Edge.BottomEdge)
        if (left and top) or (right and bottom):
            return Qt.CursorShape.SizeFDiagCursor
        if (right and top) or (left and bottom):
            return Qt.CursorShape.SizeBDiagCursor
        if left or right:
            return Qt.CursorShape.SizeHorCursor
        if top or bottom:
            return Qt.CursorShape.SizeVerCursor
        return Qt.CursorShape.ArrowCursor

    def mousePressEvent(self, a0: QMouseEvent | None) -> None:  # noqa: N802 - Qt override
        if a0 is not None and a0.button() == Qt.MouseButton.LeftButton:
            edges = self._edges_at(a0.position().toPoint())
            if edges:
                handle = self.windowHandle()
                if handle is not None and handle.startSystemResize(edges):
                    a0.accept()
                    return
                self._resize_edges = edges
                self._resize_origin = a0.globalPosition().toPoint()
                self._resize_geometry = self.geometry()
        super().mousePressEvent(a0)

    def mouseMoveEvent(self, a0: QMouseEvent | None) -> None:  # noqa: N802 - Qt override
        if a0 is None:
            super().mouseMoveEvent(a0)
            return
        if self._resize_origin is None:
            self.setCursor(QCursor(self._cursor_for(self._edges_at(a0.position().toPoint()))))
            super().mouseMoveEvent(a0)
            return

        delta = a0.globalPosition().toPoint() - self._resize_origin
        geometry = QRect(self._resize_geometry)
        minimum = self.minimumSize()
        if self._resize_edges & Qt.Edge.LeftEdge:
            geometry.setLeft(min(geometry.left() + delta.x(), geometry.right() - minimum.width()))
        if self._resize_edges & Qt.Edge.RightEdge:
            geometry.setRight(max(geometry.right() + delta.x(), geometry.left() + minimum.width()))
        if self._resize_edges & Qt.Edge.TopEdge:
            geometry.setTop(min(geometry.top() + delta.y(), geometry.bottom() - minimum.height()))
        if self._resize_edges & Qt.Edge.BottomEdge:
            geometry.setBottom(
                max(geometry.bottom() + delta.y(), geometry.top() + minimum.height())
            )
        self.setGeometry(geometry)
        super().mouseMoveEvent(a0)

    def mouseReleaseEvent(self, a0: QMouseEvent | None) -> None:  # noqa: N802 - Qt override
        self._resize_edges = Qt.Edge(0)
        self._resize_origin = None
        self.unsetCursor()
        super().mouseReleaseEvent(a0)

    def toggle_maximized(self) -> None:
        """Switch between the maximised and normal window states."""
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()
        self.sync_window_state()

    def sync_window_state(self) -> None:
        """Square off the frame while maximised, round it again otherwise."""
        maximized = self.isMaximized()
        margin = 0 if maximized else _RESIZE_MARGIN
        self._outer.setContentsMargins(margin, margin, margin, margin)
        self.frame.setObjectName('GlassFrameFlat' if maximized else 'GlassFrame')
        style = self.frame.style()
        if style is not None:
            style.unpolish(self.frame)
            style.polish(self.frame)
        self.backdrop.setGeometry(self.frame.rect())
