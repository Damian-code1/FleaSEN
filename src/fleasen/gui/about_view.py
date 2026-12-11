"""The about page."""

from __future__ import annotations

from PyQt6.QtCore import QSize, Qt, QUrl
from PyQt6.QtGui import QCursor, QDesktopServices, QIcon
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from ..utils import (
    APP_CREDITS,
    APP_NAME,
    APP_REPO,
    APP_TAGLINE,
    APP_VERSION,
    CONFIG_DIR,
    get_icon_path,
    open_folder,
)
from . import icons
from .glass import Card, Divider, faint, heading, muted

__all__ = ['AboutView']


class AboutView(QWidget):
    """Version, credits and what the replacer actually does."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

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
            self._build_identity_card(),
            self._build_credits_card(),
            self._build_how_card(),
        ]
        for card in self._cards:
            layout.addWidget(card)
        layout.addStretch(1)

    def apply_layout(self, width: int) -> None:
        """Fit this page to the width it has been given."""
        for card in self._cards:
            card.set_compact(width < 560)

    def _build_identity_card(self) -> Card:
        card = Card(accent=True)
        row = QHBoxLayout()
        row.setSpacing(14)

        icon_path = get_icon_path()
        if icon_path is not None:
            badge = QLabel()
            badge.setPixmap(QIcon(str(icon_path)).pixmap(56, 56))
            row.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)

        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(heading(APP_NAME))
        text.addWidget(muted(APP_TAGLINE))
        text.addWidget(muted(f'Versión {APP_VERSION} · reemplazos sobre la caché local'))
        row.addLayout(text, 1)

        buttons = QVBoxLayout()
        buttons.setSpacing(6)

        repo = QPushButton('Repositorio')
        repo.setIcon(icons.icon('layers', 16, '#d8d9e0'))
        repo.setIconSize(QSize(16, 16))
        repo.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        repo.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(APP_REPO)))
        buttons.addWidget(repo)

        data = QPushButton('Carpeta de datos')
        data.setIcon(icons.icon('folder', 16, '#d8d9e0'))
        data.setIconSize(QSize(16, 16))
        data.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        data.clicked.connect(self._open_config_dir)
        buttons.addWidget(data)

        row.addLayout(buttons)
        card.body.addLayout(row)
        return card

    @staticmethod
    def _build_credits_card() -> Card:
        card = Card()
        card.header('Créditos', glyph='user')

        credit = QLabel(APP_CREDITS)
        credit.setObjectName('StatBigAccent')
        card.add(credit)
        card.add(muted('Todo el crédito de este programa es suyo.'))
        card.add(Divider())
        card.add(
            faint(
                'FleaSEN deriva de Fleasion y se distribuye bajo la GPL-3.0; el texto de la '
                'licencia y el aviso del proyecto original van incluidos en el repositorio.'
            )
        )
        return card

    @staticmethod
    def _build_how_card() -> Card:
        card = Card()
        card.header(
            'Cómo funciona',
            'Sin proxy, sin certificados y sin tocar los archivos del instalador.',
            glyph='database',
        )
        card.add(Divider())

        for glyph, text in (
            ('key', 'Con tu sesión, FleaSEN descarga los bytes del objeto que llevás puesto.'),
            (
                'search',
                (
                    'Busca en la caché de Roblox la entrada que contiene exactamente esos bytes, '
                    'así no hace falta adivinar cómo se calcula su clave.'
                ),
            ),
            (
                'undo',
                (
                    'Guarda una copia de esa entrada: «Deshacer todo» devuelve los bytes '
                    'originales cuando quieras.'
                ),
            ),
            (
                'swap',
                (
                    'Escribe encima los bytes del objeto nuevo. La próxima vez que Roblox cargue '
                    'la primera ID, lee su caché y te muestra el segundo objeto.'
                ),
            ),
        ):
            row = QHBoxLayout()
            row.setSpacing(10)
            badge = QLabel()
            badge.setPixmap(icons.pixmap(glyph, 16, '#8b8c95'))
            badge.setFixedWidth(20)
            row.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(muted(text), 1)
            card.body.addLayout(row)

        card.add(Divider())
        card.add(
            faint(
                'Nada de esto sale de tu máquina: sólo vos ves el cambio, y hace falta haber '
                'cargado el objeto al menos una vez en el juego.'
            )
        )
        return card

    @staticmethod
    def _open_config_dir() -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        open_folder(CONFIG_DIR)
