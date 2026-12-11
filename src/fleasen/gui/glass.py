"""Frameless glass window chrome and the small widgets built on it."""

from __future__ import annotations

import contextlib
import ctypes
import sys
from ctypes import wintypes
from typing import TYPE_CHECKING, Final

from PyQt6.QtCore import QPoint, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QCursor, QIcon, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .backdrop import Backdrop

if TYPE_CHECKING:
    from PyQt6.QtGui import QMouseEvent, QPaintEvent, QResizeEvent, QShowEvent

__all__ = [
    'Card',
    'GlassWindow',
    'StatusPill',
    'TitleBar',
    'apply_rounded_corners',
    'apply_window_blur',
    'heading',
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
_RESIZE_MARGIN: Final = 6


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


def separator() -> QFrame:
    """Return a thin horizontal rule."""
    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFixedHeight(1)
    line.setStyleSheet('background: rgba(255, 255, 255, 0.08); border: none;')
    return line


class Card(QFrame):
    """A frosted panel that groups related controls."""

    def __init__(self, parent: QWidget | None = None, *, tight: bool = False) -> None:
        super().__init__(parent)
        self.setObjectName('CardTight' if tight else 'Card')
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(16, 14, 16, 14)
        self.body.setSpacing(10)

    def add(self, widget: QWidget, stretch: int = 0) -> None:
        """Add *widget* to the card body."""
        self.body.addWidget(widget, stretch)


class StatusPill(QWidget):
    """A small rounded indicator showing how the replacer stands."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName('StatusPill')
        self.setFixedHeight(26)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 12, 0)
        layout.setSpacing(8)
        self._dot = QLabel('●')
        self._dot.setObjectName('StatusOff')
        self._text = QLabel('Sin aplicar')
        self._text.setObjectName('Muted')
        layout.addWidget(self._dot)
        layout.addWidget(self._text)

    def set_state(self, state: str, text: str) -> None:
        """Set the pill to ``on``, ``off`` or ``busy`` with *text* beside it."""
        name = {'on': 'StatusOn', 'busy': 'StatusBusy'}.get(state, 'StatusOff')
        self._dot.setObjectName(name)
        self._text.setText(text)
        style = self._dot.style()
        if style is not None:
            style.unpolish(self._dot)
            style.polish(self._dot)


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
        self.setFixedHeight(46)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 6, 10, 6)
        layout.setSpacing(10)

        if icon is not None:
            badge = QLabel()
            badge.setPixmap(icon.pixmap(QSize(20, 20)))
            layout.addWidget(badge)

        title_label = QLabel(title)
        title_label.setObjectName('TitleText')
        layout.addWidget(title_label)

        if hint:
            hint_label = QLabel(hint)
            hint_label.setObjectName('TitleHint')
            layout.addWidget(hint_label)

        layout.addStretch(1)
        self.extra = QHBoxLayout()
        self.extra.setSpacing(8)
        layout.addLayout(self.extra)

        for text, name, signal in (
            ('―', 'WindowButton', self.minimize_requested),
            ('▢', 'WindowButton', self.maximize_requested),
            ('✕', 'CloseButton', self.close_requested),
        ):
            button = QPushButton(text)
            button.setObjectName(name if name == 'WindowButton' else 'WindowButton')
            if name == 'CloseButton':
                button.setObjectName('CloseButton')
                button.setProperty('class', 'close')
            button.setFixedSize(32, 28)
            button.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            button.clicked.connect(signal.emit)
            layout.addWidget(button)

        self._drag_origin: QPoint | None = None

    def add_widget(self, widget: QWidget) -> None:
        """Place *widget* just left of the window buttons."""
        self.extra.addWidget(widget)

    def mousePressEvent(self, a0: QMouseEvent | None) -> None:  # noqa: N802 - Qt override
        if a0 is not None and a0.button() == Qt.MouseButton.LeftButton:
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

        outer = QVBoxLayout(self)
        outer.setContentsMargins(_RESIZE_MARGIN, _RESIZE_MARGIN, _RESIZE_MARGIN, _RESIZE_MARGIN)
        outer.setSpacing(0)

        self.frame = QWidget(self)
        self.frame.setObjectName('GlassFrame')
        self.frame.setMouseTracking(True)
        self.frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        outer.addWidget(self.frame)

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
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = QPainterPath()
        rect = self.rect().adjusted(
            _RESIZE_MARGIN, _RESIZE_MARGIN, -_RESIZE_MARGIN, -_RESIZE_MARGIN
        )
        path.addRoundedRect(
            float(rect.x()), float(rect.y()), float(rect.width()), float(rect.height()), 18.0, 18.0
        )
        painter.setPen(QPen(QColor(255, 255, 255, 26), 1))
        painter.drawPath(path)
        painter.end()

    # Resizing

    def _edges_at(self, position: QPoint) -> Qt.Edge:
        if not self._resizable or self.isMaximized():
            return Qt.Edge(0)
        rect = self.rect()
        edges = Qt.Edge(0)
        if position.x() <= _RESIZE_MARGIN * 2:
            edges |= Qt.Edge.LeftEdge
        elif position.x() >= rect.width() - _RESIZE_MARGIN * 2:
            edges |= Qt.Edge.RightEdge
        if position.y() <= _RESIZE_MARGIN * 2:
            edges |= Qt.Edge.TopEdge
        elif position.y() >= rect.height() - _RESIZE_MARGIN * 2:
            edges |= Qt.Edge.BottomEdge
        return edges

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
