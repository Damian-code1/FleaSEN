"""The window backdrop: a picture, a dimming veil and optional snow.

Everything is drawn into one widget that sits behind the pages, so the
rest of the interface stays ordinary transparent Qt widgets.

The cost of a frame is kept to one blit plus a handful of small ones: the
picture is scaled once per resize into a cached pixmap, each flake size is
pre-rendered into its own small pixmap, and the snow only animates while
the window is actually visible. Nothing is scaled or antialiased per
frame, and when snow is off the widget stops repainting entirely.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from PyQt6.QtCore import QPoint, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter, QPixmap, QRadialGradient
from PyQt6.QtWidgets import QWidget

from ..utils.paths import get_asset_path

if TYPE_CHECKING:
    from PyQt6.QtGui import QHideEvent, QPaintEvent, QResizeEvent, QShowEvent

__all__ = ['BACKGROUND_FILENAME', 'Backdrop']

BACKGROUND_FILENAME: Final = 'background.png'

_FRAME_MS: Final = 33
# One flake per this many pixels of window, so a small window is not a
# blizzard and a big one is not empty.
_PIXELS_PER_FLAKE: Final = 14000
_MIN_FLAKES: Final = 18
_MAX_FLAKES: Final = 70
_FLAKE_SIZES: Final = (2, 3, 4, 5)


@dataclass(slots=True)
class _Flake:
    """One falling particle, in widget coordinates."""

    x: float
    y: float
    size: int
    fall: float
    drift: float
    phase: float
    alpha: float


class Backdrop(QWidget):
    """Paints the picture, the veil and the snow behind everything else."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.lower()

        self._source = QPixmap()
        self._scaled = QPixmap()
        self._flake_pixmaps: dict[int, QPixmap] = {}
        self._flakes: list[_Flake] = []
        self._random = random.Random(20261211)  # noqa: S311 - snow, not secrets

        self._picture_enabled = True
        self._snow_enabled = True
        self._dim = 55
        self._tint = QColor(10, 10, 14)

        self._timer = QTimer(self)
        self._timer.setInterval(_FRAME_MS)
        self._timer.timeout.connect(self._step)

        self._load_source()

    # Configuration

    def configure(
        self,
        *,
        picture: bool | None = None,
        snow: bool | None = None,
        dim: int | None = None,
        tint: QColor | None = None,
    ) -> None:
        """Apply any subset of the backdrop settings and repaint once."""
        if picture is not None:
            self._picture_enabled = bool(picture)
        if snow is not None:
            self._snow_enabled = bool(snow)
        if dim is not None:
            self._dim = max(0, min(100, int(dim)))
        if tint is not None:
            self._tint = tint
        self._sync_timer()
        self.update()

    @property
    def has_picture(self) -> bool:
        """Return True when the background image was found and loaded."""
        return not self._source.isNull()

    # Lifecycle

    def _load_source(self) -> None:
        path = get_asset_path(BACKGROUND_FILENAME)
        if path is not None and path.exists():
            self._source = QPixmap(str(path))

    def _sync_timer(self) -> None:
        wants_animation = self._snow_enabled and self.isVisible()
        if wants_animation and not self._timer.isActive():
            self._timer.start()
        elif not wants_animation and self._timer.isActive():
            self._timer.stop()

    def showEvent(self, a0: QShowEvent | None) -> None:  # noqa: N802 - Qt override
        super().showEvent(a0)
        self._sync_timer()

    def hideEvent(self, a0: QHideEvent | None) -> None:  # noqa: N802 - Qt override
        super().hideEvent(a0)
        self._timer.stop()

    def resizeEvent(self, a0: QResizeEvent | None) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(a0)
        self._rescale()
        self._reseed()

    # Painting helpers

    def _rescale(self) -> None:
        if self._source.isNull() or self.width() <= 0 or self.height() <= 0:
            self._scaled = QPixmap()
            return
        self._scaled = self._source.scaled(
            self.size(),
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )

    def _flake_pixmap(self, size: int) -> QPixmap:
        pixmap = self._flake_pixmaps.get(size)
        if pixmap is not None:
            return pixmap
        diameter = size * 3
        pixmap = QPixmap(diameter, diameter)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        centre = diameter / 2
        gradient = QRadialGradient(centre, centre, centre)
        gradient.setColorAt(0.0, QColor(255, 255, 255, 235))
        gradient.setColorAt(0.45, QColor(255, 255, 255, 120))
        gradient.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        painter.drawEllipse(0, 0, diameter, diameter)
        painter.end()
        self._flake_pixmaps[size] = pixmap
        return pixmap

    def _reseed(self) -> None:
        width, height = self.width(), self.height()
        if width <= 0 or height <= 0:
            self._flakes = []
            return
        wanted = max(_MIN_FLAKES, min(_MAX_FLAKES, (width * height) // _PIXELS_PER_FLAKE))
        rng = self._random
        while len(self._flakes) > wanted:
            self._flakes.pop()
        while len(self._flakes) < wanted:
            self._flakes.append(
                _Flake(
                    x=rng.uniform(0, width),
                    y=rng.uniform(-height, height),
                    size=rng.choice(_FLAKE_SIZES),
                    fall=rng.uniform(0.35, 1.25),
                    drift=rng.uniform(0.18, 0.55),
                    phase=rng.uniform(0, math.tau),
                    alpha=rng.uniform(0.22, 0.62),
                )
            )

    def _step(self) -> None:
        if not self._flakes:
            self._reseed()
        height = self.height()
        width = self.width()
        rng = self._random
        for flake in self._flakes:
            flake.phase += 0.03
            flake.y += flake.fall + flake.size * 0.18
            flake.x += math.sin(flake.phase) * flake.drift
            if flake.y - flake.size > height:
                flake.y = -flake.size * 2.0
                flake.x = rng.uniform(0, width)
            elif flake.x < -8:
                flake.x = width + 4
            elif flake.x > width + 8:
                flake.x = -4
        self.update()

    # Paint

    def paintEvent(self, a0: QPaintEvent | None) -> None:  # noqa: N802 - Qt override
        del a0
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        if self._picture_enabled and not self._scaled.isNull():
            offset_x = (self.width() - self._scaled.width()) // 2
            offset_y = (self.height() - self._scaled.height()) // 2
            painter.drawPixmap(QPoint(offset_x, offset_y), self._scaled)
            veil = QColor(self._tint)
            veil.setAlpha(int(255 * self._dim / 100))
            painter.fillRect(self.rect(), veil)
        else:
            solid = QColor(self._tint)
            solid.setAlpha(255)
            painter.fillRect(self.rect(), solid)

        if not self._snow_enabled:
            painter.end()
            return

        painter.setOpacity(1.0)
        for flake in self._flakes:
            pixmap = self._flake_pixmap(flake.size)
            painter.setOpacity(flake.alpha)
            painter.drawPixmap(int(flake.x), int(flake.y), pixmap)
        painter.end()
