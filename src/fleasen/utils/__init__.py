"""Utilities package."""

from __future__ import annotations

from .logging import LogBuffer, log_buffer
from .metadata import APP_CREDITS, APP_NAME, APP_REPO, APP_TAGLINE, APP_VERSION
from .paths import (
    APP_CACHE_DIR,
    CONFIG_DIR,
    CONFIG_FILE,
    ICON_FILENAME,
    LOCAL_APPDATA,
    LOG_FILE,
    LOGS_DIR,
    PROFILES_DIR,
    ROBLOX_PROCESS,
    ROBLOX_STUDIO_PROCESS,
    STORAGE_DB,
    STORAGE_DB_GDK,
    USER_HOME,
    get_asset_path,
    get_icon_path,
)
from .plural import format_count, pluralize
from .threading import run_in_thread
from .windows import (
    close_roblox_gracefully,
    delete_cache,
    is_roblox_running,
    open_folder,
    terminate_roblox,
    wait_for_roblox_exit,
)

__all__ = [
    'APP_CACHE_DIR',
    'APP_CREDITS',
    'APP_NAME',
    'APP_REPO',
    'APP_TAGLINE',
    'APP_VERSION',
    'CONFIG_DIR',
    'CONFIG_FILE',
    'ICON_FILENAME',
    'LOCAL_APPDATA',
    'LOGS_DIR',
    'LOG_FILE',
    'PROFILES_DIR',
    'ROBLOX_PROCESS',
    'ROBLOX_STUDIO_PROCESS',
    'STORAGE_DB',
    'STORAGE_DB_GDK',
    'USER_HOME',
    'LogBuffer',
    'close_roblox_gracefully',
    'delete_cache',
    'format_count',
    'get_asset_path',
    'get_icon_path',
    'is_roblox_running',
    'log_buffer',
    'open_folder',
    'pluralize',
    'run_in_thread',
    'terminate_roblox',
    'wait_for_roblox_exit',
]
