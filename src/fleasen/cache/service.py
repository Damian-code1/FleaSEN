"""Ties the configuration, the session cookie and the cache together.

The cookie lives here and nowhere else: it is held in memory for as long
as FleaSEN is open, never written to the settings file, never logged, and
never sent anywhere but roblox.com.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..utils import STORAGE_DB, is_roblox_running, log_buffer
from ..utils.paths import CONFIG_DIR, LOCAL_APPDATA
from .roblox_api import RobloxAssetClient, looks_like_roblosecurity
from .store import RobloxCache
from .swapper import CacheSwapper, SwapStatus
from .watch import EntryWatcher

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ..config import ConfigManager
    from .swapper import SwapResult

__all__ = ['SwapService', 'count_cached_entries', 'local_cache']

_BACKUP_DIR_NAME = 'cache-backups'


def local_cache() -> RobloxCache:
    """Return a handle to this machine's Roblox asset cache."""
    return RobloxCache(STORAGE_DB, LOCAL_APPDATA / 'Roblox' / 'rbx-storage')


def count_cached_entries() -> int:
    """Return how many entries the Roblox cache holds, or ``0``."""
    cache = local_cache()
    if not cache.exists():
        return 0
    try:
        cache.open()
        return cache.entry_count()
    except Exception:
        return 0
    finally:
        cache.close()


class SwapService:
    """Applies the active profile's rules to the Roblox cache."""

    def __init__(self, config: ConfigManager) -> None:
        self._config = config
        self._client = RobloxAssetClient()
        self._cache = local_cache()
        self._watcher = EntryWatcher(local_cache)

    # Session cookie

    @property
    def has_cookie(self) -> bool:
        """Return True when a session cookie is loaded for this run."""
        return self._client.has_cookie

    def set_cookie(self, cookie: str) -> bool:
        """Hold *cookie* in memory, and say whether it looks like one.

        The value is never stored on disk and never written to the log;
        only whether one is present is ever reported.
        """
        self._client.set_cookie(cookie)
        valid = looks_like_roblosecurity(cookie)
        log_buffer.log(
            'Swap',
            'Session cookie loaded for this run'
            if valid
            else 'Session cookie cleared or not recognised',
        )
        return valid

    # Cache

    @property
    def backup_dir(self) -> Path:
        """Return where original cache entries are kept before a swap."""
        return CONFIG_DIR / _BACKUP_DIR_NAME

    def cache_available(self) -> bool:
        """Return True when this machine has a Roblox cache to work with."""
        return self._cache.exists()

    @staticmethod
    def roblox_is_open() -> bool:
        """Return True while the Roblox client holds its own cache."""
        return is_roblox_running()

    def cached_entries(self) -> int:
        """Return how many entries the Roblox cache holds, or 0."""
        return count_cached_entries()

    # Work

    def apply_active_profile(self, *, progress: Callable[[str], None] | None = None) -> SwapResult:
        """Apply every enabled rule of the active profile, then watch them."""
        rules = self._config.get_rules(self._config.active_profile)
        swapper = CacheSwapper(
            self._client,
            self._cache,
            self.backup_dir,
            protect=self._config.protect_entries,
        )
        try:
            result = swapper.apply(rules, progress=progress)
        finally:
            swapper.forget_downloads()
            self._cache.close()
        self._watch(result)
        return result

    def _watch(self, result: SwapResult) -> None:
        """Follow what the client does to the entries this run wrote."""
        written = {
            outcome.entry_key: outcome.written_body
            for outcome in result.outcomes
            if outcome.status is SwapStatus.APPLIED and outcome.entry_key
        }
        originals = {
            outcome.entry_key: outcome.original_body
            for outcome in result.outcomes
            if outcome.status is SwapStatus.APPLIED and outcome.entry_key
        }
        self._watcher.start(written, originals)

    def stop_watching(self) -> None:
        """Stop following the written entries."""
        self._watcher.stop()

    def restore(self) -> int:
        """Undo every swap this machine still has a backup for."""
        self._watcher.stop()
        swapper = CacheSwapper(self._client, self._cache, self.backup_dir)
        try:
            return swapper.restore_all()
        finally:
            self._cache.close()
