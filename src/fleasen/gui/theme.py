"""Colour palette, runtime theme state and the stylesheet for the interface."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = [
    'ACCENTS',
    'Accent',
    'accent_for',
    'build_stylesheet',
    'glass_tint',
    'reduced_motion',
    'runtime_accent',
    'set_reduced_motion',
    'set_runtime_accent',
]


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

    def mix(self, amount: float) -> str:
        """Return the primary colour lightened towards white by *amount*."""
        channels = (min(255, round(channel + (255 - channel) * amount)) for channel in self.rgb)
        return '#' + ''.join(f'{channel:02x}' for channel in channels)


ACCENTS: Final[tuple[Accent, ...]] = (
    Accent('violet', 'Violeta', '#8b5cf6', '#22d3ee'),
    Accent('cyan', 'Cian', '#22d3ee', '#6366f1'),
    Accent('magenta', 'Magenta', '#f472b6', '#8b5cf6'),
    Accent('lime', 'Lima', '#a3e635', '#22d3ee'),
    Accent('amber', 'Ámbar', '#fbbf24', '#f472b6'),
)

_DEFAULT_ACCENT: Final = ACCENTS[0]

_SURFACE: Final = (10, 10, 14)
_TEXT: Final = '#f6f6f8'
_TEXT_MUTED: Final = '#b4b5bb'
_TEXT_FAINT: Final = '#7c7d84'
_DANGER: Final = '#f87171'
_SUCCESS: Final = '#4ade80'
_WARNING: Final = '#fbbf24'

# Every control that takes typing or a click is this tall, so a row of
# them lines up whatever it holds.
CONTROL_HEIGHT: Final = 34

_runtime_accent = _DEFAULT_ACCENT
_reduced_motion = False


def accent_for(key: str) -> Accent:
    """Return the accent named *key*, or the default accent."""
    for accent in ACCENTS:
        if accent.key == key:
            return accent
    return _DEFAULT_ACCENT


def runtime_accent() -> Accent:
    """Return the accent the painted widgets should draw with."""
    return _runtime_accent


def set_runtime_accent(key: str) -> None:
    """Tell the painted widgets which accent is in force."""
    global _runtime_accent  # noqa: PLW0603 - one process-wide theme
    _runtime_accent = accent_for(key)


def reduced_motion() -> bool:
    """Return whether painted widgets should skip their animations."""
    return _reduced_motion


def set_reduced_motion(value: bool) -> None:
    """Turn the painted widgets' animations on or off."""
    global _reduced_motion  # noqa: PLW0603 - one process-wide theme
    _reduced_motion = bool(value)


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
    card_hover = 0.58
    frame = max(0.06, min(0.70, opacity / 100 * 0.38))
    stroke = 'rgba(255, 255, 255, 0.11)'
    stroke_strong = 'rgba(255, 255, 255, 0.20)'
    height = CONTROL_HEIGHT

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
        border-radius: 16px;
    }}

    QWidget#GlassFrameFlat {{
        background: {_shade(frame)};
        border: none;
        border-radius: 0px;
    }}

    /* Title bar */

    QWidget#TitleBar {{
        background: transparent;
    }}
    QLabel#TitleText {{
        font-size: 14px;
        font-weight: 700;
        letter-spacing: 0.3px;
    }}
    QLabel#TitleHint {{
        color: {_TEXT_FAINT};
        font-size: 11px;
    }}
    QFrame#TitleRule {{
        background: {stroke};
        border: none;
    }}

    QPushButton#WindowButton, QPushButton#CloseButton {{
        background: transparent;
        border: none;
        border-radius: 9px;
        padding: 0px;
        min-width: 34px;
        min-height: 28px;
    }}
    QPushButton#WindowButton:hover {{
        background: rgba(255, 255, 255, 0.10);
    }}
    QPushButton#WindowButton:pressed {{
        background: rgba(255, 255, 255, 0.05);
    }}
    QPushButton#CloseButton:hover {{
        background: rgba(248, 113, 113, 0.80);
    }}
    QPushButton#CloseButton:pressed {{
        background: rgba(220, 90, 90, 0.90);
    }}

    /* Navigation */

    QWidget#Sidebar {{
        background: {_surface(card * 0.42)};
        border: none;
        border-right: 1px solid {stroke};
        border-top-left-radius: 16px;
        border-bottom-left-radius: 16px;
    }}
    QWidget#SidebarFlat {{
        background: {_surface(card * 0.42)};
        border: none;
        border-right: 1px solid {stroke};
        border-radius: 0px;
    }}
    QLabel#NavSection {{
        color: {_TEXT_FAINT};
        font-size: 10px;
        font-weight: 700;
        letter-spacing: 1.2px;
        padding: 2px 6px;
    }}

    QPushButton#NavButton {{
        background: transparent;
        border: 1px solid transparent;
        border-radius: 11px;
        padding: 9px 12px;
        text-align: left;
        font-size: 13px;
        font-weight: 500;
        color: rgba(233, 233, 242, 0.74);
        min-height: 20px;
    }}
    QPushButton#NavButton:hover {{
        background: rgba(255, 255, 255, 0.07);
        color: {_TEXT};
    }}
    QPushButton#NavButton:checked {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
            stop:0 {accent.rgba(0.30)}, stop:1 {accent.rgba(0.10)});
        border: 1px solid {accent.rgba(0.40)};
        color: {_TEXT};
        font-weight: 600;
    }}
    QPushButton#NavRailButton {{
        background: transparent;
        border: 1px solid transparent;
        border-radius: 11px;
        padding: 0px;
        min-width: 40px;
        min-height: 40px;
    }}
    QPushButton#NavRailButton:hover {{
        background: rgba(255, 255, 255, 0.08);
    }}
    QPushButton#NavRailButton:checked {{
        background: {accent.rgba(0.24)};
        border: 1px solid {accent.rgba(0.42)};
    }}

    /* Cards */

    QWidget#Card {{
        background: {_surface(card)};
        border: 1px solid {stroke};
        border-radius: 14px;
    }}
    QWidget#Card:hover {{
        background: {_surface(card_hover)};
        border: 1px solid rgba(255, 255, 255, 0.15);
    }}
    QWidget#CardTight {{
        background: {_surface(card * 0.72)};
        border: 1px solid {stroke};
        border-radius: 12px;
    }}
    QWidget#CardAccent {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
            stop:0 {accent.rgba(0.16)}, stop:1 rgba(13, 13, 21, 0.62));
        border: 1px solid {accent.rgba(0.30)};
        border-radius: 14px;
    }}
    QFrame#Divider {{
        background: {stroke};
        border: none;
    }}

    /* Type */

    QLabel#Heading {{
        font-size: 18px;
        font-weight: 700;
        letter-spacing: 0.2px;
    }}
    QLabel#SubHeading {{
        font-size: 14px;
        font-weight: 700;
        letter-spacing: 0.1px;
    }}
    QLabel#Muted {{
        color: {_TEXT_MUTED};
    }}
    QLabel#Faint {{
        color: {_TEXT_FAINT};
        font-size: 12px;
    }}
    QLabel#Accent {{
        color: {accent.primary};
        font-weight: 700;
    }}
    QLabel#StatBig {{
        font-size: 25px;
        font-weight: 800;
        letter-spacing: -0.5px;
        color: {_TEXT};
    }}
    QLabel#StatBigAccent {{
        font-size: 25px;
        font-weight: 800;
        letter-spacing: -0.5px;
        color: {accent.primary};
    }}
    QLabel#StatBigWarn {{
        font-size: 25px;
        font-weight: 800;
        letter-spacing: -0.5px;
        color: {_WARNING};
    }}
    QLabel#StatBigDanger {{
        font-size: 25px;
        font-weight: 800;
        letter-spacing: -0.5px;
        color: {_DANGER};
    }}
    QLabel#StatCaption {{
        color: {_TEXT_FAINT};
        font-size: 11px;
        font-weight: 600;
        letter-spacing: 0.4px;
    }}
    QLabel#EmptyTitle {{
        font-size: 14px;
        font-weight: 600;
        color: {_TEXT_MUTED};
    }}
    QLabel#EmptyBody {{
        color: {_TEXT_FAINT};
    }}
    QLabel#Ok {{
        color: {_SUCCESS};
    }}
    QLabel#Warn {{
        color: {_WARNING};
    }}
    QLabel#Bad {{
        color: {_DANGER};
    }}

    /* Buttons */

    QPushButton {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 rgba(255, 255, 255, 0.10), stop:1 rgba(255, 255, 255, 0.05));
        border: 1px solid {stroke};
        border-radius: 10px;
        padding: 0px 15px;
        min-height: {height}px;
        font-weight: 600;
    }}
    QPushButton::menu-indicator {{
        image: none;
        width: 0px;
    }}
    QPushButton:hover {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 rgba(255, 255, 255, 0.16), stop:1 rgba(255, 255, 255, 0.09));
        border: 1px solid {stroke_strong};
    }}
    QPushButton:pressed {{
        background: rgba(255, 255, 255, 0.04);
        border: 1px solid {stroke};
    }}
    QPushButton:focus {{
        border: 1px solid {accent.rgba(0.65)};
    }}
    QPushButton:disabled {{
        color: rgba(233, 233, 242, 0.32);
        background: rgba(255, 255, 255, 0.03);
        border: 1px solid rgba(255, 255, 255, 0.06);
    }}

    QPushButton#Primary {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
            stop:0 {accent.primary}, stop:1 {accent.secondary});
        border: 1px solid {accent.rgba(0.0)};
        color: #0b0b12;
        font-weight: 800;
    }}
    QPushButton#Primary:hover {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
            stop:0 {accent.mix(0.18)}, stop:1 {accent.secondary});
    }}
    QPushButton#Primary:pressed {{
        background: {accent.primary};
    }}
    QPushButton#Primary:disabled {{
        background: rgba(255, 255, 255, 0.07);
        color: rgba(233, 233, 242, 0.32);
        border: 1px solid rgba(255, 255, 255, 0.06);
    }}

    QPushButton#Ghost {{
        background: transparent;
        border: 1px solid {stroke};
        color: {_TEXT_MUTED};
    }}
    QPushButton#Ghost:hover {{
        background: rgba(255, 255, 255, 0.07);
        color: {_TEXT};
    }}

    QPushButton#Danger {{
        background: rgba(248, 113, 113, 0.10);
        color: {_DANGER};
        border: 1px solid rgba(248, 113, 113, 0.30);
    }}
    QPushButton#Danger:hover {{
        background: rgba(248, 113, 113, 0.20);
        border: 1px solid rgba(248, 113, 113, 0.50);
    }}

    QPushButton#Chip {{
        padding: 0px 11px;
        min-height: 30px;
        font-size: 12px;
        border-radius: 9px;
    }}
    QPushButton#IconButton {{
        padding: 0px;
        min-width: {height}px;
        min-height: {height}px;
        border-radius: 10px;
    }}
    QPushButton#RowAction, QPushButton#RowDelete {{
        background: transparent;
        border: 1px solid transparent;
        border-radius: 8px;
        padding: 0px;
        min-width: 28px;
        min-height: 26px;
    }}
    QPushButton#RowAction:hover {{
        background: rgba(255, 255, 255, 0.14);
    }}
    QPushButton#RowDelete:hover {{
        background: rgba(248, 113, 113, 0.22);
    }}

    /* Fields */

    QLineEdit, QSpinBox, QComboBox {{
        background: rgba(255, 255, 255, 0.045);
        border: 1px solid {stroke};
        border-radius: 10px;
        padding: 0px 12px;
        min-height: {height}px;
        selection-background-color: {accent.rgba(0.5)};
    }}
    QLineEdit:hover, QComboBox:hover {{
        background: rgba(255, 255, 255, 0.07);
    }}
    QLineEdit:focus, QSpinBox:focus, QComboBox:focus {{
        border: 1px solid {accent.rgba(0.75)};
        background: rgba(255, 255, 255, 0.08);
    }}
    QLineEdit[state="ok"] {{
        border: 1px solid rgba(74, 222, 128, 0.55);
    }}
    QLineEdit[state="bad"] {{
        border: 1px solid rgba(248, 113, 113, 0.60);
    }}
    QComboBox::drop-down {{
        border: none;
        width: 24px;
    }}
    QComboBox::down-arrow {{
        image: none;
        width: 0px;
    }}
    QComboBox QAbstractItemView {{
        background: #14151e;
        border: 1px solid {stroke_strong};
        border-radius: 10px;
        padding: 4px;
        selection-background-color: {accent.rgba(0.35)};
    }}

    /* Tables */

    QTableWidget {{
        background: transparent;
        border: none;
        gridline-color: transparent;
        selection-background-color: {accent.rgba(0.20)};
    }}
    QTableWidget::item {{
        padding: 7px 8px;
        border-bottom: 1px solid rgba(255, 255, 255, 0.045);
    }}
    QTableWidget::item:hover {{
        background: rgba(255, 255, 255, 0.04);
    }}
    QTableWidget::item:selected {{
        background: {accent.rgba(0.20)};
        color: {_TEXT};
    }}
    QHeaderView {{
        background: transparent;
        border: none;
    }}
    QHeaderView::section {{
        background: transparent;
        border: none;
        border-bottom: 1px solid {stroke};
        padding: 6px 8px;
        color: {_TEXT_FAINT};
        font-weight: 700;
        text-transform: uppercase;
        font-size: 10px;
        letter-spacing: 0.8px;
    }}
    QTableCornerButton::section {{
        background: transparent;
        border: none;
    }}

    /* Scrollbars */

    QScrollBar:vertical {{
        background: transparent;
        width: 11px;
        margin: 4px 2px 4px 2px;
    }}
    QScrollBar::handle:vertical {{
        background: rgba(255, 255, 255, 0.14);
        border-radius: 5px;
        min-height: 34px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {accent.rgba(0.55)};
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 11px;
        margin: 2px 4px 2px 4px;
    }}
    QScrollBar::handle:horizontal {{
        background: rgba(255, 255, 255, 0.14);
        border-radius: 5px;
        min-width: 34px;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: {accent.rgba(0.55)};
    }}
    QScrollBar::add-line, QScrollBar::sub-line {{
        height: 0px;
        width: 0px;
    }}
    QScrollBar::add-page, QScrollBar::sub-page {{
        background: transparent;
    }}

    /* Text areas */

    QPlainTextEdit, QTextEdit {{
        background: rgba(0, 0, 0, 0.30);
        border: 1px solid {stroke};
        border-radius: 12px;
        padding: 10px;
        font-family: 'Cascadia Mono', 'Consolas', monospace;
        font-size: 12px;
        selection-background-color: {accent.rgba(0.4)};
    }}

    /* Checkboxes kept for table rows */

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

    /* Sliders */

    QSlider::groove:horizontal {{
        height: 5px;
        border-radius: 3px;
        background: rgba(255, 255, 255, 0.13);
    }}
    QSlider::sub-page:horizontal {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
            stop:0 {accent.rgba(0.65)}, stop:1 {accent.primary});
        border-radius: 3px;
    }}
    QSlider::handle:horizontal {{
        width: 15px;
        height: 15px;
        margin: -6px 0;
        border-radius: 8px;
        background: #ffffff;
        border: 2px solid {accent.rgba(0.0)};
    }}
    QSlider::handle:horizontal:hover {{
        border: 2px solid {accent.rgba(0.55)};
    }}

    QToolTip {{
        background: #14151e;
        color: {_TEXT};
        border: 1px solid {stroke_strong};
        border-radius: 8px;
        padding: 6px 9px;
    }}

    /* Status */

    QWidget#StatusPill {{
        border-radius: 14px;
        border: 1px solid {stroke};
        background: rgba(255, 255, 255, 0.05);
    }}
    QWidget#StatusChip {{
        border-radius: 12px;
        border: 1px solid {stroke};
        background: rgba(255, 255, 255, 0.04);
    }}
    QLabel#StatusText {{
        font-size: 12px;
        font-weight: 600;
    }}
    QLabel#StatusSub {{
        color: {_TEXT_FAINT};
        font-size: 11px;
    }}

    QMenu {{
        background: #14151e;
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
