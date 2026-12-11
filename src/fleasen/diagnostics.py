"""The diagnostic report: one file that explains a failed run without guessing.

Everything a swap that did not take could come from is written here side by
side: what FleaSEN is, how it is configured, which rules are in effect,
whether this machine's Roblox cache is where it should be and how much it
holds, how many original entries are backed up, and the tail of the log.
Reading those together is what turns "no me cambió nada" into a cause.
"""

from __future__ import annotations

import platform
import sys
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from .utils import (
    APP_NAME,
    APP_VERSION,
    CONFIG_FILE,
    LOGS_DIR,
    STORAGE_DB,
    is_roblox_running,
    log_buffer,
)

if TYPE_CHECKING:
    from pathlib import Path

    from .config import ConfigManager

__all__ = ['REPORT_PREFIX', 'build_report', 'save_report']

REPORT_PREFIX = 'fleasen-diagnostico'
_LOG_TAIL_LINES = 400
_BACKUP_DIR_NAME = 'cache-backups'


def _section(title: str) -> str:
    return f'\n{"=" * 70}\n{title}\n{"=" * 70}'


def _environment_lines() -> list[str]:
    return [
        f'{APP_NAME} {APP_VERSION}',
        f'Generated: {datetime.now(tz=UTC).astimezone():%Y-%m-%d %H:%M:%S}',
        f'Frozen build: {"yes" if getattr(sys, "frozen", False) else "no"}',
        f'Python: {platform.python_version()} ({sys.executable})',
        f'OS: {platform.platform()}',
        f'Roblox running: {"yes" if is_roblox_running() else "no"}',
        f'Settings file: {CONFIG_FILE}',
    ]


def _settings_lines(config: ConfigManager | None) -> list[str]:
    if config is None:
        return ['  (settings unavailable)']
    try:
        settings: dict[str, Any] = dict(config.settings)
    except Exception as exc:
        return [f'  (settings unreadable: {exc})']
    # window_geometry is a blob and says nothing about a failed swap.
    settings.pop('window_geometry', None)
    return [f'  {key} = {settings[key]!r}' for key in sorted(settings)]


def _rules_lines(config: ConfigManager | None) -> list[str]:
    if config is None:
        return ['  (rules unavailable)']
    try:
        replacements, removals = config.get_all_replacements()
        lines = [
            f'  Active profile: {config.active_profile}',
            f'  Enabled profiles: {", ".join(config.enabled_profiles) or "none"}',
            f'  Replacements in effect: {len(replacements)}',
            f'  Rules with no replacement id: {len(removals)}',
        ]
        lines.extend(
            f'    {target} -> {replacement}' for target, replacement in replacements.items()
        )
        lines.extend(
            f'    {target} -> (no replacement; cannot be applied)' for target in sorted(removals)
        )
    except Exception as exc:
        return [f'  (rules unreadable: {exc})']
    return lines


def _cache_lines() -> list[str]:
    from .cache.service import count_cached_entries, local_cache
    from .utils.paths import CONFIG_DIR

    cache = local_cache()
    lines = [f'  Storage database: {STORAGE_DB}']
    try:
        exists = STORAGE_DB.exists()
        size = STORAGE_DB.stat().st_size if exists else 0
    except OSError as exc:
        lines.append(f'  (database unreadable: {exc})')
    else:
        lines.extend(
            (
                f'  Exists: {exists}',
                f'  Size: {size} bytes',
                f'  Store directory: {cache.store_dir} (exists={cache.store_dir.exists()})',
                f'  Entries: {count_cached_entries()}',
            )
        )

    backups = CONFIG_DIR / _BACKUP_DIR_NAME
    try:
        count = len(list(backups.glob('*.rbxh'))) if backups.exists() else 0
    except OSError as exc:
        lines.append(f'  Backups: unreadable ({exc})')
    else:
        lines.append(f'  Original entries backed up: {count} in {backups}')
    return lines


def _log_tail_lines() -> list[str]:
    entries = log_buffer.get_all()
    return entries[-_LOG_TAIL_LINES:] or ['  (log is empty)']


def build_report(config: ConfigManager | None = None) -> str:
    """Return the full diagnostic report as text."""
    blocks: list[str] = [
        f'{APP_NAME} diagnostic report',
        '\n'.join(_environment_lines()),
        _section('SETTINGS'),
        '\n'.join(_settings_lines(config)),
        _section('REPLACEMENT RULES'),
        '\n'.join(_rules_lines(config)),
        _section('ROBLOX CACHE'),
        '\n'.join(_cache_lines()),
        _section(f'LOG (last {_LOG_TAIL_LINES} entries)'),
        '\n'.join(_log_tail_lines()),
        '',
    ]
    return '\n'.join(blocks)


def save_report(config: ConfigManager | None = None) -> Path:
    """Write the diagnostic report next to the log file and return its path."""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = f'{datetime.now(tz=UTC).astimezone():%Y%m%d-%H%M%S}'
    target = LOGS_DIR / f'{REPORT_PREFIX}-{stamp}.txt'
    target.write_text(build_report(config), encoding='utf-8')
    log_buffer.log('Debug', f'Diagnostic report written to {target}')
    return target
