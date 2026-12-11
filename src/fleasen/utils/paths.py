"""Application paths and constants."""

from __future__ import annotations

import os
import sys
from pathlib import Path

__all__ = [
    'APP_CACHE_DIR',
    'CONFIG_DIR',
    'CONFIG_FILE',
    'ICON_FILENAME',
    'LOCAL_APPDATA',
    'LOGS_DIR',
    'LOG_FILE',
    'PROFILES_DIR',
    'PROXY_CA_DIR',
    'PROXY_PORT',
    'ROBLOX_PROCESS',
    'ROBLOX_STUDIO_PROCESS',
    'STORAGE_DB',
    'STORAGE_DB_GDK',
    'USER_HOME',
    'get_asset_path',
    'get_icon_path',
]

ROBLOX_PROCESS = 'RobloxPlayerBeta.exe'
ROBLOX_STUDIO_PROCESS = 'RobloxStudioBeta.exe'

# Loopback port the Roblox Player is pointed at through its proxy environment.
PROXY_PORT = 58443

ICON_FILENAME = 'fleasen.ico'

_LOCAL_APPDATA_OVERRIDE_ARG = '--fleasen-user-localappdata='


def _get_user_home() -> Path:
    value = os.environ.get('FLEASEN_USER_HOME')
    if value:
        return Path(os.path.expandvars(value)).expanduser()
    return Path.home()


def _get_local_appdata() -> Path:
    for arg in sys.argv[1:]:
        if arg.startswith(_LOCAL_APPDATA_OVERRIDE_ARG):
            value = arg.split('=', 1)[1].strip().strip('"')
            if value:
                return Path(os.path.expandvars(value))

    local_appdata = os.environ.get('LOCALAPPDATA')
    if local_appdata:
        return Path(local_appdata)
    return USER_HOME / 'AppData' / 'Local'


USER_HOME = _get_user_home()
LOCAL_APPDATA = _get_local_appdata()

# Roblox content caches that must be dropped so assets are re-fetched.
STORAGE_DB = LOCAL_APPDATA / 'Roblox' / 'rbx-storage.db'
STORAGE_DB_GDK = LOCAL_APPDATA / 'RobloxPCGDK' / 'rbx-storage.db'

CONFIG_DIR = LOCAL_APPDATA / 'FleaSEN'
APP_CACHE_DIR = CONFIG_DIR / 'cache'
CONFIG_FILE = CONFIG_DIR / 'settings.json'
PROFILES_DIR = CONFIG_DIR / 'profiles'
LOGS_DIR = CONFIG_DIR / 'logs'
LOG_FILE = LOGS_DIR / 'fleasen.log'
PROXY_CA_DIR = CONFIG_DIR / 'proxy_ca'


def get_asset_path(filename: str) -> Path | None:
    """Return a bundled asset by name, or ``None`` when it is missing.

    Works the same from a source checkout and from the frozen build, where
    PyInstaller unpacks the assets beside ``sys._MEIPASS``.
    """
    base = Path(getattr(sys, '_MEIPASS', Path(__file__).parent.parent))
    for candidate in (base / 'assets' / filename, base / filename):
        if candidate.exists():
            return candidate
    return None


def get_icon_path() -> Path | None:
    """Return the bundled application icon, or ``None`` when it is missing."""
    return get_asset_path(ICON_FILENAME)
