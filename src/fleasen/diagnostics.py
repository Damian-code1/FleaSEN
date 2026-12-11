"""The diagnostic report: one file that explains a failed run without guessing.

Everything a black screen in Roblox could come from is written here side by
side: what FleaSEN is, how it is configured, whether the FleaSEN CA is really
inside the ``cacert.pem`` of the Roblox build on disk, how many connections
reached the proxy and what each of them is doing right now, and the tail of the
log. Reading those together is what turns "no carga nada" into a cause.
"""

from __future__ import annotations

import platform
import ssl
import sys
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from .proxy.trace import tracer
from .utils import (
    APP_NAME,
    APP_VERSION,
    CONFIG_FILE,
    LOGS_DIR,
    PROXY_PORT,
    is_roblox_running,
    log_buffer,
)

if TYPE_CHECKING:
    from pathlib import Path

    from .config import ConfigManager

__all__ = ['REPORT_PREFIX', 'build_report', 'save_report']

REPORT_PREFIX = 'fleasen-diagnostico'
_LOG_TAIL_LINES = 400


def _section(title: str) -> str:
    return f'\n{"=" * 70}\n{title}\n{"=" * 70}'


def _environment_lines() -> list[str]:
    return [
        f'{APP_NAME} {APP_VERSION}',
        f'Generated: {datetime.now(tz=UTC).astimezone():%Y-%m-%d %H:%M:%S}',
        f'Frozen build: {"yes" if getattr(sys, "frozen", False) else "no"}',
        f'Python: {platform.python_version()} ({sys.executable})',
        f'OpenSSL: {ssl.OPENSSL_VERSION}',
        f'OS: {platform.platform()}',
        f'Proxy port: {PROXY_PORT}',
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
    # window_geometry is a blob and says nothing about a failed launch.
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
            f'  Removals in effect: {len(removals)}',
        ]
        lines.extend(
            f'    {target} -> {replacement}' for target, replacement in replacements.items()
        )
        lines.extend(f'    {target} -> removed' for target in sorted(removals))
    except Exception as exc:
        return [f'  (rules unreadable: {exc})']
    return lines


def _certificate_lines() -> list[str]:
    try:
        from .proxy.master import describe_roblox_ca_state

        states = describe_roblox_ca_state()
    except Exception as exc:
        return [f'  (certificate state unavailable: {exc})']

    if not states:
        return ['  (no Roblox install found on disk)']

    lines: list[str] = []
    for state in states:
        if state.get('error'):
            lines.append(f'  {state.get("path", "?")}: {state["error"]}')
            continue
        counts = (
            f'    exists={state.get("exists")} size={state.get("size")} '
            f'certs={state.get("total_certs")} '
            f'fleasen={state.get("fleasen_certs")} '
            f'current={state.get("current_fleasen_certs")} '
            f'healthy={state.get("healthy")}'
        )
        lines.extend((f'  {state.get("install", "?")} -> {state.get("path", "?")}', counts))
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
        _section('ROBLOX CERTIFICATE BUNDLES'),
        '\n'.join(_certificate_lines()),
        _section('PROXY CONNECTIONS'),
        tracer.snapshot(),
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
