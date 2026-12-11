"""Windows per-user autostart entry."""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path
from typing import Final

from .logging import log_buffer
from .metadata import APP_NAME

__all__ = ['is_autostart_enabled', 'set_autostart']

_RUN_KEY: Final = r'Software\Microsoft\Windows\CurrentVersion\Run'
_VALUE_NAME: Final = APP_NAME


def _autostart_command() -> str:
    """Return the command Windows should run at sign-in."""
    executable = Path(sys.executable)
    if getattr(sys, 'frozen', False):
        return f'"{executable}"'
    entry = Path(__file__).resolve().parents[2].parent / 'launcher.py'
    if entry.exists():
        return f'"{executable}" "{entry}"'
    return f'"{executable}" -m fleasen'


def _write_autostart_value(*, enabled: bool) -> None:
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, _VALUE_NAME, 0, winreg.REG_SZ, _autostart_command())
        else:
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteValue(key, _VALUE_NAME)


def is_autostart_enabled() -> bool:
    """Return whether the autostart entry exists."""
    if sys.platform != 'win32':
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, _VALUE_NAME)
    except OSError:
        return False
    return bool(value)


def set_autostart(enabled: bool) -> bool:
    """Create or delete the autostart entry; return whether it succeeded."""
    if sys.platform != 'win32':
        return False

    try:
        _write_autostart_value(enabled=enabled)
    except OSError as exc:
        log_buffer.log('Autostart', f'Could not update the autostart entry: {exc}')
        return False
    log_buffer.log('Autostart', 'Enabled' if enabled else 'Disabled')
    return True
