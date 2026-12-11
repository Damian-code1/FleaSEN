"""Graphical interface package."""

from __future__ import annotations

from .about_view import AboutView
from .activity_view import ActivityView
from .dashboard import Dashboard
from .glass import Card, GlassWindow, StatusPill, TitleBar
from .replacer_view import ReplacerView
from .settings_view import SettingsView
from .theme import ACCENTS, build_stylesheet, glass_tint

__all__ = [
    'ACCENTS',
    'AboutView',
    'ActivityView',
    'Card',
    'Dashboard',
    'GlassWindow',
    'ReplacerView',
    'SettingsView',
    'StatusPill',
    'TitleBar',
    'build_stylesheet',
    'glass_tint',
]
