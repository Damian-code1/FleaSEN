"""Configuration package."""

from __future__ import annotations

from .manager import (
    DEFAULT_PROFILE_NAME,
    DEFAULT_SETTINGS,
    SETTINGS_VERSION,
    ConfigManager,
    ReplacementRule,
    is_valid_profile_name,
    new_rule_id,
    parse_asset_id,
)

__all__ = [
    'DEFAULT_PROFILE_NAME',
    'DEFAULT_SETTINGS',
    'SETTINGS_VERSION',
    'ConfigManager',
    'ReplacementRule',
    'is_valid_profile_name',
    'new_rule_id',
    'parse_asset_id',
]
