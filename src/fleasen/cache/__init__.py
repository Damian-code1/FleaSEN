"""The cache-based replacer: swap asset bytes without any proxy."""

from __future__ import annotations

from .entry import CacheEntry, EntryFormatError, parse_entry
from .roblox_api import (
    AssetLocation,
    AssetResolutionError,
    RobloxAssetClient,
    looks_like_roblosecurity,
)
from .service import SwapService
from .store import CacheLockedError, CacheSlot, RobloxCache
from .swapper import CacheSwapper, SwapOutcome, SwapResult, SwapStatus

__all__ = [
    'AssetLocation',
    'AssetResolutionError',
    'CacheEntry',
    'CacheLockedError',
    'CacheSlot',
    'CacheSwapper',
    'EntryFormatError',
    'RobloxAssetClient',
    'RobloxCache',
    'SwapOutcome',
    'SwapResult',
    'SwapService',
    'SwapStatus',
    'looks_like_roblosecurity',
    'parse_entry',
]
