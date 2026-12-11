"""The about page."""

from __future__ import annotations

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QCursor, QDesktopServices, QIcon
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..utils import (
    APP_CREDITS,
    APP_NAME,
    APP_REPO,
    APP_TAGLINE,
    APP_VERSION,
    CONFIG_DIR,
    PROXY_PORT,
    get_icon_path,
    open_folder,
)
from .glass import Card, heading, muted, separator

__all__ = ['AboutView']


class AboutView(QWidget):
    """Version, credits and what the proxy actually does."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        layout.addWidget(self._build_identity_card())
        layout.addWidget(self._build_credits_card())
        layout.addWidget(self._build_how_card())
        layout.addStretch(1)

    def _build_identity_card(self) -> QWidget:
        card = Card()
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
        text.addWidget(muted(f'Versión {APP_VERSION} · proxy local en el puerto {PROXY_PORT}'))
        row.addLayout(text, 1)

        buttons = QVBoxLayout()
        buttons.setSpacing(6)

        repo = QPushButton('Repositorio')
        repo.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        repo.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(APP_REPO)))
        buttons.addWidget(repo)

        data = QPushButton('Carpeta de datos')
        data.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        data.clicked.connect(self._open_config_dir)
        buttons.addWidget(data)

        row.addLayout(buttons)
        card.body.addLayout(row)
        return card

    @staticmethod
    def _build_credits_card() -> QWidget:
        card = Card()
        card.add(heading('Créditos', sub=True))

        credit = QLabel(APP_CREDITS)
        credit.setObjectName('StatBig')
        card.add(credit)
        card.add(muted('Todo el crédito de este programa es suyo.'))
        card.add(separator())
        card.add(
            muted(
                'FleaSEN deriva de Fleasion y se distribuye bajo la GPL-3.0; el texto de la '
                'licencia y el aviso del proyecto original van incluidos en el repositorio.'
            )
        )
        return card

    @staticmethod
    def _build_how_card() -> QWidget:
        card = Card()
        card.add(heading('Cómo funciona', sub=True))
        card.add(
            muted(
                'FleaSEN levanta un proxy en tu propio equipo y vuelve a lanzar el cliente de '
                'Roblox apuntando a él. Cuando el cliente pide un lote de objetos, FleaSEN '
                'cambia las IDs que tengas en el perfil activo por las que hayas elegido, o las '
                'quita del lote si dejaste la casilla vacía. Nada de esto sale de tu máquina: '
                'sólo tú ves el cambio, y los archivos originales de Roblox no se tocan.'
            )
        )
        return card

    @staticmethod
    def _open_config_dir() -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        open_folder(CONFIG_DIR)
