"""Colour palette and stylesheet for the glass interface."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = ['ACCENTS', 'Accent', 'accent_for', 'build_stylesheet', 'glass_tint']


@dataclass(frozen=True, slots=True)
class Accent:
    """One selectable accent colour.

    Attributes
    ----------
    key
        Stable identifier stored in the settings file.
    label
        Name shown in the interface.
    primary
        Main accent colour, as ``#rrggbb``.
    secondary
        Gradient partner used for glows and highlights.
    """

    key: str
    label: str
    primary: str
    secondary: str

    @property
    def rgb(self) -> tuple[int, int, int]:
        """Return the primary colour as an RGB triple."""
        value = self.primary.lstrip('#')
        return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)

    def rgba(self, alpha: float) -> str:
        """Return the primary colour as a CSS ``rgba()`` string."""
        red, green, blue = self.rgb
        return f'rgba({red}, {green}, {blue}, {alpha:.3f})'


ACCENTS: Final[tuple[Accent, ...]] = (
    Accent('violet', 'Violeta', '#8b5cf6', '#22d3ee'),
    Accent('cyan', 'Cian', '#22d3ee', '#6366f1'),
    Accent('magenta', 'Magenta', '#f472b6', '#8b5cf6'),
    Accent('lime', 'Lima', '#a3e635', '#22d3ee'),
    Accent('amber', 'Ámbar', '#fbbf24', '#f472b6'),
)

_DEFAULT_ACCENT: Final = ACCENTS[0]

# Base surface, in the order: window backdrop, raised card, hovered card.
_SURFACE: Final = (10, 10, 14)
_TEXT: Final = '#f6f6f8'
_TEXT_MUTED: Final = '#b4b5bb'
_TEXT_FAINT: Final = '#7c7d84'
_DANGER: Final = '#f87171'
_SUCCESS: Final = '#4ade80'


def accent_for(key: str) -> Accent:
    """Return the accent named *key*, or the default accent."""
    for accent in ACCENTS:
        if accent.key == key:
            return accent
    return _DEFAULT_ACCENT


def glass_tint(opacity: int) -> tuple[int, int, int, int]:
    """Return the ABGR tint the Windows blur effect is given.

    Parameters
    ----------
    opacity
        Window opacity percentage from the settings, 35 to 100.
    """
    alpha = max(0, min(255, round(opacity / 100 * 230)))
    red, green, blue = _SURFACE
    return alpha, blue, green, red


def _surface(alpha: float) -> str:
    """Return a panel fill: dark glass over whatever is behind it."""
    red, green, blue = _SURFACE
    return f'rgba({red + 3}, {green + 3}, {blue + 7}, {alpha:.3f})'


def _shade(alpha: float) -> str:
    """Return the dark veil used by the window frame itself."""
    red, green, blue = _SURFACE
    return f'rgba({red}, {green}, {blue}, {alpha:.3f})'


def build_stylesheet(accent_key: str, opacity: int) -> str:
    """Return the application stylesheet for *accent_key* at *opacity*.

    Parameters
    ----------
    accent_key
        Accent identifier from the settings.
    opacity
        Window opacity percentage, 35 to 100. Lower values let more of the
        desktop through the frosted panels.
    """
    accent = accent_for(accent_key)
    # Panels are dark glass rather than a white film: the backdrop picture
    # is a photograph, and a white film over it leaves text sitting on
    # whatever happens to be behind that part of the image. Dark glass
    # keeps every label readable while the picture still shows at the
    # window edges, between the cards and through the panels themselves.
    card = 0.52
    card_hover = 0.60
    frame = max(0.06, min(0.70, opacity / 100 * 0.38))
    stroke = 'rgba(255, 255, 255, 0.13)'
    stroke_strong = 'rgba(255, 255, 255, 0.22)'

    return f"""
    * {{
        font-family: 'Segoe UI Variable Display', 'Segoe UI', sans-serif;
        font-size: 13px;
        color: {_TEXT};
        outline: none;
    }}

    QWidget#GlassRoot {{
        background: transparent;
    }}

    QWidget#GlassFrame {{
        background: {_shade(frame)};
        border: 1px solid {stroke_strong};
        border-radius: 18px;
    }}

    QWidget#TitleBar {{
        background: transparent;
    }}

    QLabel#TitleText {{
        font-size: 14px;
        font-weight: 600;
        letter-spacing: 0.4px;
    }}

    QLabel#TitleHint {{
        color: {_TEXT_MUTED};
        font-size: 11px;
    }}

    QPushButton#WindowButton {{
        background: transparent;
        border: none;
        border-radius: 8px;
        padding: 0px;
        font-size: 14px;
        color: {_TEXT_MUTED};
        min-width: 30px;
        min-height: 26px;
    }}
    QPushButton#WindowButton:hover {{
        background: rgba(255, 255, 255, 0.10);
        color: {_TEXT};
    }}
    QPushButton#CloseButton {{
        background: transparent;
        border: none;
        border-radius: 8px;
        padding: 0px;
        font-size: 13px;
        color: {_TEXT_MUTED};
        min-width: 30px;
        min-height: 26px;
    }}
    QPushButton#CloseButton:hover {{
        background: rgba(248, 113, 113, 0.75);
        color: #ffffff;
    }}

    QWidget#Sidebar {{
        background: {_surface(card * 0.45)};
        border: none;
        border-right: 1px solid {stroke};
        border-top-left-radius: 18px;
        border-bottom-left-radius: 18px;
    }}

    QPushButton#NavButton {{
        background: transparent;
        border: 1px solid transparent;
        border-radius: 12px;
        padding: 10px 14px;
        text-align: left;
        font-size: 13px;
        font-weight: 500;
        color: rgba(233, 233, 242, 0.78);
    }}
    QPushButton#NavButton:hover {{
        background: rgba(255, 255, 255, 0.07);
        color: {_TEXT};
    }}
    QPushButton#NavButton:checked {{
        background: {accent.rgba(0.20)};
        border: 1px solid {accent.rgba(0.45)};
        color: {_TEXT};
        font-weight: 600;
    }}

    QWidget#Card {{
        background: {_surface(card)};
        border: 1px solid {stroke};
        border-radius: 16px;
    }}
    QWidget#Card:hover {{
        background: {_surface(card_hover)};
    }}
    QWidget#CardTight {{
        background: {_surface(card * 0.75)};
        border: 1px solid {stroke};
        border-radius: 12px;
    }}

    QLabel#Heading {{
        font-size: 19px;
        font-weight: 600;
        letter-spacing: 0.2px;
    }}
    QLabel#SubHeading {{
        font-size: 14px;
        font-weight: 600;
    }}
    QLabel#Muted {{
        color: {_TEXT_MUTED};
    }}
    QLabel#Accent {{
        color: {accent.primary};
        font-weight: 600;
    }}
    QLabel#StatBig {{
        font-size: 26px;
        font-weight: 700;
        color: {accent.primary};
    }}

    QPushButton {{
        background: rgba(255, 255, 255, 0.07);
        border: 1px solid {stroke};
        border-radius: 10px;
        padding: 8px 16px;
        font-weight: 500;
    }}
    QPushButton::menu-indicator {{
        image: none;
        width: 0px;
    }}
    QPushButton:hover {{
        background: rgba(255, 255, 255, 0.12);
        border: 1px solid {stroke_strong};
    }}
    QPushButton:pressed {{
        background: rgba(255, 255, 255, 0.05);
    }}
    QPushButton#RowAction, QPushButton#RowDelete {{
        background: transparent;
        border: 1px solid transparent;
        border-radius: 7px;
        padding: 0px;
        font-size: 13px;
        color: {_TEXT_MUTED};
    }}
    QPushButton#RowAction:hover {{
        background: rgba(255, 255, 255, 0.14);
        color: {_TEXT};
    }}
    QPushButton#RowDelete:hover {{
        background: rgba(248, 113, 113, 0.22);
        color: {_DANGER};
    }}

    QPushButton#Chip {{
        padding: 7px 11px;
        font-size: 12px;
    }}
    QPushButton:disabled {{
        color: rgba(233, 233, 242, 0.35);
        background: rgba(255, 255, 255, 0.03);
    }}

    QPushButton#Primary {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
            stop:0 {accent.primary}, stop:1 {accent.secondary});
        border: none;
        color: #0b0b12;
        font-weight: 700;
    }}
    QPushButton#Primary:hover {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
            stop:0 {accent.secondary}, stop:1 {accent.primary});
    }}
    QPushButton#Danger {{
        color: {_DANGER};
        border: 1px solid rgba(248, 113, 113, 0.35);
    }}
    QPushButton#Danger:hover {{
        background: rgba(248, 113, 113, 0.18);
    }}

    QLineEdit, QSpinBox, QComboBox {{
        background: rgba(255, 255, 255, 0.05);
        border: 1px solid {stroke};
        border-radius: 10px;
        padding: 8px 12px;
        selection-background-color: {accent.rgba(0.5)};
    }}
    QLineEdit:focus, QSpinBox:focus, QComboBox:focus {{
        border: 1px solid {accent.rgba(0.7)};
        background: rgba(255, 255, 255, 0.08);
    }}
    QLineEdit::placeholder {{
        color: rgba(155, 155, 180, 0.8);
    }}

    QComboBox::drop-down {{
        border: none;
        width: 22px;
    }}
    QComboBox QAbstractItemView {{
        background: #15161f;
        border: 1px solid {stroke_strong};
        border-radius: 10px;
        padding: 4px;
        selection-background-color: {accent.rgba(0.35)};
    }}

    QTableWidget {{
        background: transparent;
        border: none;
        gridline-color: transparent;
        selection-background-color: {accent.rgba(0.22)};
    }}
    QTableWidget::item {{
        padding: 8px 6px;
        border-bottom: 1px solid rgba(255, 255, 255, 0.05);
    }}
    QTableWidget::item:selected {{
        background: {accent.rgba(0.22)};
        color: {_TEXT};
    }}
    QHeaderView {{
        background: transparent;
        border: none;
    }}
    QHeaderView::section {{
        background: transparent;
        border: none;
        border-bottom: 1px solid {stroke_strong};
        padding: 8px 6px;
        color: {_TEXT_MUTED};
        font-weight: 600;
        text-transform: uppercase;
        font-size: 11px;
    }}
    QTableCornerButton::section {{
        background: transparent;
        border: none;
    }}

    QScrollBar:vertical {{
        background: transparent;
        width: 10px;
        margin: 4px 2px 4px 2px;
    }}
    QScrollBar::handle:vertical {{
        background: rgba(255, 255, 255, 0.16);
        border-radius: 5px;
        min-height: 30px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {accent.rgba(0.6)};
    }}
    QScrollBar::add-line, QScrollBar::sub-line {{
        height: 0px;
        width: 0px;
    }}
    QScrollBar::add-page, QScrollBar::sub-page {{
        background: transparent;
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 10px;
        margin: 2px 4px 2px 4px;
    }}
    QScrollBar::handle:horizontal {{
        background: rgba(255, 255, 255, 0.16);
        border-radius: 5px;
        min-width: 30px;
    }}

    QPlainTextEdit, QTextEdit {{
        background: rgba(0, 0, 0, 0.28);
        border: 1px solid {stroke};
        border-radius: 12px;
        padding: 10px;
        font-family: 'Cascadia Mono', 'Consolas', monospace;
        font-size: 12px;
        selection-background-color: {accent.rgba(0.4)};
    }}

    QCheckBox {{
        spacing: 10px;
    }}
    QCheckBox::indicator {{
        width: 18px;
        height: 18px;
        border-radius: 6px;
        border: 1px solid {stroke_strong};
        background: rgba(255, 255, 255, 0.05);
    }}
    QCheckBox::indicator:hover {{
        border: 1px solid {accent.rgba(0.6)};
    }}
    QCheckBox::indicator:checked {{
        background: {accent.primary};
        border: 1px solid {accent.primary};
    }}

    QSlider::groove:horizontal {{
        height: 4px;
        border-radius: 2px;
        background: rgba(255, 255, 255, 0.14);
    }}
    QSlider::sub-page:horizontal {{
        background: {accent.primary};
        border-radius: 2px;
    }}
    QSlider::handle:horizontal {{
        width: 14px;
        height: 14px;
        margin: -6px 0;
        border-radius: 7px;
        background: #ffffff;
    }}

    QToolTip {{
        background: #15161f;
        color: {_TEXT};
        border: 1px solid {stroke_strong};
        border-radius: 8px;
        padding: 6px 8px;
    }}

    QWidget#StatusPill {{
        border-radius: 13px;
        border: 1px solid {stroke};
        background: rgba(255, 255, 255, 0.05);
    }}
    QLabel#StatusOn {{
        color: {_SUCCESS};
        font-weight: 600;
    }}
    QLabel#StatusOff {{
        color: {_TEXT_MUTED};
        font-weight: 600;
    }}
    QLabel#StatusBusy {{
        color: {accent.primary};
        font-weight: 600;
    }}

    QMenu {{
        background: #15161f;
        border: 1px solid {stroke_strong};
        border-radius: 10px;
        padding: 6px;
    }}
    QMenu::item {{
        padding: 7px 18px;
        border-radius: 7px;
    }}
    QMenu::item:selected {{
        background: {accent.rgba(0.3)};
    }}
    QMenu::separator {{
        height: 1px;
        background: {stroke};
        margin: 5px 8px;
    }}
    """
