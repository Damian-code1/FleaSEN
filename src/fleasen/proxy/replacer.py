"""Asset-ID replacement applied to Roblox batch requests.

Roblox asks ``assetdelivery.roblox.com/v1/assets/batch`` for every asset it is
about to download. The request body is a JSON array of entries, each carrying
an ``assetId`` and a ``requestId``. Swapping ``assetId`` before the request
reaches Roblox makes the client download, cache and render a different asset,
locally and for this machine only. Dropping an entry removes the asset.
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from ..utils import format_count, log_buffer

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from ..config.manager import ConfigManager

__all__ = ['AssetReplacer', 'ReplacementEvent', 'normalize_asset_id']

_ACTIVITY_LIMIT: Final = 200
# A batch request arriving at all is the single most useful fact in a failed
# run, so the first few are logged even when no rule matches them.
_BATCH_LOG_FIRST: Final = 3
_BATCH_LOG_EVERY: Final = 50


@dataclass(frozen=True, slots=True)
class ReplacementEvent:
    """One applied swap or removal, for the activity view."""

    timestamp: float
    target_id: int
    replacement_id: int

    @property
    def removed(self) -> bool:
        """Return whether the asset was stripped instead of swapped."""
        return self.replacement_id == 0


def normalize_asset_id(value: object) -> int | None:
    """Return *value* as an asset ID, or ``None`` when it is not one.

    Roblox sends asset IDs as JSON numbers in some builds and as numeric
    strings in others, so both forms must match configured rules.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


class AssetReplacer:
    """Rewrites Roblox asset batch requests from the configured rules."""

    def __init__(self, config_manager: ConfigManager) -> None:
        self.config_manager = config_manager
        self._lock = threading.Lock()
        self._activity: deque[ReplacementEvent] = deque(maxlen=_ACTIVITY_LIMIT)
        self._listeners: list[Callable[[ReplacementEvent], None]] = []
        self._applied = 0
        self._removed = 0
        self._batches = 0
        self._seen_generation = config_manager.replacements_generation

    # Activity

    def add_listener(self, callback: Callable[[ReplacementEvent], None]) -> None:
        """Register a callback invoked for every applied swap."""
        with self._lock:
            self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[ReplacementEvent], None]) -> None:
        """Remove a previously registered callback."""
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)

    def recent_activity(self) -> list[ReplacementEvent]:
        """Return the most recent swaps, oldest first."""
        with self._lock:
            return list(self._activity)

    @property
    def applied_count(self) -> int:
        """Return how many swaps have been applied since launch."""
        with self._lock:
            return self._applied

    @property
    def removed_count(self) -> int:
        """Return how many assets have been stripped since launch."""
        with self._lock:
            return self._removed

    def reset(self, reason: str = '') -> None:
        """Clear counters and activity, e.g. when the proxy stops."""
        with self._lock:
            had_activity = bool(self._activity)
            self._activity.clear()
            self._applied = 0
            self._removed = 0
            self._batches = 0
            self._seen_generation = self.config_manager.replacements_generation
        if reason and had_activity:
            log_buffer.log('Replacer', f'Cleared replacement activity ({reason})')

    def _record(self, target_id: int, replacement_id: int) -> None:
        event = ReplacementEvent(time.time(), target_id, replacement_id)
        with self._lock:
            self._activity.append(event)
            if replacement_id:
                self._applied += 1
            else:
                self._removed += 1
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(event)
            except Exception as exc:
                log_buffer.log('Replacer', f'Activity listener failed: {exc}')

    # Interception

    def current_rules(self) -> tuple[dict[int, int], set[int]]:
        """Return the live ``(replacements, removals)`` pair."""
        generation = self.config_manager.replacements_generation
        with self._lock:
            stale = generation != self._seen_generation
            self._seen_generation = generation
        if stale:
            log_buffer.log('Replacer', 'Replacement rules changed; using the new set')
        return self.config_manager.get_all_replacements()

    def process_batch_request(self, body: bytes) -> bytes:
        """Return the batch request body with every rule applied.

        Parameters
        ----------
        body
            The decompressed JSON body Roblox sent.

        Returns
        -------
        bytes
            The rewritten body, or *body* unchanged when nothing matched.
        """
        if not body:
            return body

        with self._lock:
            self._batches += 1
            batch = self._batches
        announce = batch <= _BATCH_LOG_FIRST or batch % _BATCH_LOG_EVERY == 0

        replacements, removals = self.current_rules()
        if not replacements and not removals:
            if announce:
                log_buffer.log(
                    'Replacer',
                    f'Batch #{batch} arrived ({len(body)} bytes) with no rules in effect; '
                    f'forwarded untouched',
                )
            return body

        try:
            data: Any = json.loads(body)
        except ValueError:
            log_buffer.log('Replacer', f'Batch #{batch} is not valid JSON; forwarded untouched')
            return body
        if not isinstance(data, list):
            log_buffer.log('Replacer', f'Batch #{batch} is not a JSON array; forwarded untouched')
            return body

        if announce:
            log_buffer.log(
                'Replacer',
                f'Batch #{batch} arrived with {format_count(len(data), "asset")}; '
                f'{len(replacements)} replacements and {len(removals)} removals in effect',
            )

        kept, dropped = self._apply_removals(data, removals)
        swapped = self._apply_replacements(kept, replacements)

        if not dropped and not swapped:
            return body
        if dropped:
            log_buffer.log('Replacer', f'Removed {format_count(dropped, "asset")}')
        return json.dumps(kept, separators=(',', ':')).encode('utf-8')

    def _apply_removals(
        self, entries: Iterable[object], removals: set[int]
    ) -> tuple[list[Any], int]:
        if not removals:
            return list(entries), 0
        kept: list[Any] = []
        dropped = 0
        for entry in entries:
            if isinstance(entry, dict):
                asset_id = normalize_asset_id(entry.get('assetId'))
                if asset_id is not None and asset_id in removals:
                    dropped += 1
                    self._record(asset_id, 0)
                    continue
            kept.append(entry)
        return kept, dropped

    def _apply_replacements(self, entries: list[Any], replacements: dict[int, int]) -> int:
        if not replacements:
            return 0
        swapped = 0
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            asset_id = normalize_asset_id(entry.get('assetId'))
            if asset_id is None:
                continue
            replacement_id = replacements.get(asset_id)
            if replacement_id is None:
                continue
            # Roblox sends the ID as a number in some builds and as a numeric
            # string in others; answer in the shape the client used.
            entry['assetId'] = (
                str(replacement_id) if isinstance(entry.get('assetId'), str) else replacement_id
            )
            swapped += 1
            self._record(asset_id, replacement_id)
            log_buffer.log('Replacer', f'Replaced {asset_id} -> {replacement_id}')
        return swapped
