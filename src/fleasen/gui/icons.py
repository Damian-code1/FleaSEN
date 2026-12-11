"""Line icons painted at runtime, so the interface ships no image files.

Every icon is described on a 24x24 grid as a handful of strokes, drawn with
rounded caps in whatever colour the caller asks for and rendered above the
screen's pixel ratio so it stays crisp when Windows scales the window.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPainterPath, QPen, QPixmap

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ['ICON_NAMES', 'icon', 'pixmap']

_GRID: Final = 24.0
_STROKE: Final = 1.8
_SUPERSAMPLE: Final = 3.0

_Shape = tuple[Any, ...]

# Shapes are named tuples of floats on the 24-grid: a polyline with a closed
# flag, an outlined circle, a filled disc, a rounded rectangle, or an arc.
_ICONS: Final[dict[str, tuple[_Shape, ...]]] = {
    'swap': (
        ('poly', ((4.0, 9.0), (19.0, 9.0)), False),
        ('poly', ((15.5, 5.5), (19.0, 9.0), (15.5, 12.5)), False),
        ('poly', ((20.0, 15.0), (5.0, 15.0)), False),
        ('poly', ((8.5, 11.5), (5.0, 15.0), (8.5, 18.5)), False),
    ),
    'activity': (
        (
            'poly',
            ((3.0, 14.0), (8.0, 14.0), (10.5, 7.0), (14.0, 18.0), (16.0, 13.0), (21.0, 13.0)),
            False,
        ),
    ),
    'sliders': (
        ('poly', ((4.0, 7.0), (20.0, 7.0)), False),
        ('poly', ((4.0, 12.0), (20.0, 12.0)), False),
        ('poly', ((4.0, 17.0), (20.0, 17.0)), False),
        ('disc', 9.0, 7.0, 2.6),
        ('disc', 15.5, 12.0, 2.6),
        ('disc', 7.5, 17.0, 2.6),
    ),
    'info': (
        ('circle', 12.0, 12.0, 8.6),
        ('poly', ((12.0, 11.0), (12.0, 16.5)), False),
        ('disc', 12.0, 7.8, 1.1),
    ),
    'plus': (
        ('poly', ((12.0, 5.5), (12.0, 18.5)), False),
        ('poly', ((5.5, 12.0), (18.5, 12.0)), False),
    ),
    'check': (('poly', ((5.0, 12.8), (9.8, 17.6), (19.0, 6.6)), False),),
    'cross': (
        ('poly', ((6.4, 6.4), (17.6, 17.6)), False),
        ('poly', ((17.6, 6.4), (6.4, 17.6)), False),
    ),
    'pencil': (
        (
            'poly',
            ((4.0, 20.0), (5.2, 15.2), (15.8, 4.6), (19.4, 8.2), (8.8, 18.8), (4.0, 20.0)),
            True,
        ),
        ('poly', ((13.8, 6.6), (17.4, 10.2)), False),
    ),
    'trash': (
        ('poly', ((4.0, 6.8), (20.0, 6.8)), False),
        ('poly', ((6.4, 6.8), (7.4, 20.0), (16.6, 20.0), (17.6, 6.8)), False),
        ('poly', ((9.4, 6.8), (9.4, 4.0), (14.6, 4.0), (14.6, 6.8)), False),
        ('poly', ((10.2, 10.6), (10.2, 16.6)), False),
        ('poly', ((13.8, 10.6), (13.8, 16.6)), False),
    ),
    'search': (
        ('circle', 10.8, 10.8, 6.2),
        ('poly', ((15.4, 15.4), (20.0, 20.0)), False),
    ),
    'folder': (
        (
            'poly',
            ((3.2, 19.2), (3.2, 5.6), (9.2, 5.6), (11.2, 8.6), (20.8, 8.6), (20.8, 19.2)),
            True,
        ),
    ),
    'refresh': (
        ('arc', 4.4, 4.4, 15.2, 15.2, 40.0, 280.0),
        ('poly', ((20.0, 4.0), (19.6, 9.4), (14.4, 8.4)), False),
    ),
    'undo': (
        ('arc', 4.4, 5.4, 15.2, 15.2, 140.0, -270.0),
        ('poly', ((4.0, 5.0), (4.6, 10.4), (9.8, 9.2)), False),
    ),
    'key': (
        ('circle', 7.6, 16.4, 3.6),
        ('poly', ((10.2, 13.8), (19.8, 4.2)), False),
        ('poly', ((16.4, 7.6), (19.0, 10.2)), False),
        ('poly', ((13.8, 10.2), (16.4, 12.8)), False),
    ),
    'snow': (
        ('poly', ((12.0, 3.4), (12.0, 20.6)), False),
        ('poly', ((4.6, 7.7), (19.4, 16.3)), False),
        ('poly', ((4.6, 16.3), (19.4, 7.7)), False),
        ('poly', ((9.4, 5.6), (12.0, 7.6), (14.6, 5.6)), False),
        ('poly', ((9.4, 18.4), (12.0, 16.4), (14.6, 18.4)), False),
    ),
    'minimize': (('poly', ((6.0, 12.0), (18.0, 12.0)), False),),
    'maximize': (('rect', 6.0, 6.0, 12.0, 12.0, 2.4),),
    'restore': (
        ('rect', 4.8, 8.4, 10.8, 10.8, 2.2),
        ('poly', ((8.4, 8.4), (8.4, 4.8), (19.2, 4.8), (19.2, 15.6), (15.6, 15.6)), False),
    ),
    'chevron': (('poly', ((7.5, 10.0), (12.0, 14.6), (16.5, 10.0)), False),),
    'dots': (
        ('disc', 6.0, 12.0, 1.7),
        ('disc', 12.0, 12.0, 1.7),
        ('disc', 18.0, 12.0, 1.7),
    ),
    'disc': (('disc', 12.0, 12.0, 5.0),),
    'alert': (
        ('poly', ((12.0, 3.6), (21.2, 19.6), (2.8, 19.6)), True),
        ('poly', ((12.0, 9.6), (12.0, 14.2)), False),
        ('disc', 12.0, 16.8, 1.1),
    ),
    'clock': (
        ('circle', 12.0, 12.0, 8.4),
        ('poly', ((12.0, 6.8), (12.0, 12.4), (16.0, 14.4)), False),
    ),
    'database': (
        ('arc', 4.0, 3.4, 16.0, 6.0, 0.0, 360.0),
        ('poly', ((4.0, 6.4), (4.0, 17.6)), False),
        ('poly', ((20.0, 6.4), (20.0, 17.6)), False),
        ('arc', 4.0, 14.6, 16.0, 6.0, 180.0, 180.0),
        ('arc', 4.0, 9.0, 16.0, 6.0, 180.0, 180.0),
    ),
    'play': (('poly', ((8.0, 5.4), (19.0, 12.0), (8.0, 18.6)), True),),
    'power': (
        ('arc', 4.6, 4.6, 14.8, 14.8, 60.0, 240.0),
        ('poly', ((12.0, 3.0), (12.0, 11.0)), False),
    ),
    'user': (
        ('circle', 12.0, 8.4, 4.0),
        ('arc', 4.6, 13.2, 14.8, 14.8, 20.0, 140.0),
    ),
    'layers': (
        ('poly', ((12.0, 3.6), (20.8, 8.2), (12.0, 12.8), (3.2, 8.2)), True),
        ('poly', ((3.2, 12.6), (12.0, 17.2), (20.8, 12.6)), False),
        ('poly', ((3.2, 16.4), (12.0, 21.0), (20.8, 16.4)), False),
    ),
}

ICON_NAMES: Final = tuple(sorted(_ICONS))

_cache: dict[tuple[str, int, str, float, float], QPixmap] = {}


def _append(path: QPainterPath, shape: _Shape, *, fills: QPainterPath) -> None:
    kind = shape[0]
    if kind == 'poly':
        points: Sequence[tuple[float, float]] = shape[1]
        path.moveTo(QPointF(*points[0]))
        for point in points[1:]:
            path.lineTo(QPointF(*point))
        if shape[2]:
            path.closeSubpath()
    elif kind == 'circle':
        _, cx, cy, radius = shape
        path.addEllipse(QPointF(cx, cy), radius, radius)
    elif kind == 'disc':
        _, cx, cy, radius = shape
        fills.addEllipse(QPointF(cx, cy), radius, radius)
    elif kind == 'rect':
        _, x, y, width, height, radius = shape
        path.addRoundedRect(QRectF(x, y, width, height), radius, radius)
    elif kind == 'arc':
        _, x, y, width, height, start, span = shape
        path.arcMoveTo(QRectF(x, y, width, height), start)
        path.arcTo(QRectF(x, y, width, height), start, span)


def _device_ratio() -> float:
    app = QGuiApplication.instance()
    if app is None:
        return _SUPERSAMPLE
    screen = QGuiApplication.primaryScreen()
    ratio = screen.devicePixelRatio() if screen is not None else 1.0
    return max(_SUPERSAMPLE, ratio)


def pixmap(
    name: str, size: int = 18, color: str = '#f6f6f8', *, stroke: float = _STROKE
) -> QPixmap:
    """Return the icon *name* drawn at *size* logical pixels in *color*."""
    ratio = _device_ratio()
    key = (name, size, color, stroke, ratio)
    cached = _cache.get(key)
    if cached is not None:
        return cached

    shapes = _ICONS.get(name)
    canvas = QPixmap(int(size * ratio), int(size * ratio))
    canvas.setDevicePixelRatio(ratio)
    canvas.fill(QColor(0, 0, 0, 0))
    if not shapes:
        _cache[key] = canvas
        return canvas

    strokes = QPainterPath()
    fills = QPainterPath()
    for shape in shapes:
        _append(strokes, shape, fills=fills)

    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    # The pixmap carries the ratio, so the painter already works in logical
    # pixels: scaling by it again would draw the icon off the canvas.
    scale = size / _GRID
    painter.scale(scale, scale)
    pen = QPen(QColor(color), stroke)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(strokes)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawPath(fills)
    painter.end()

    _cache[key] = canvas
    return canvas


def icon(name: str, size: int = 18, color: str = '#f6f6f8') -> QIcon:
    """Return the icon *name* as a :class:`QIcon`."""
    return QIcon(pixmap(name, size, color))
