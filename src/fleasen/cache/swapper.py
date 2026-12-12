"""Swap one asset's bytes for another's inside Roblox's own cache.

The whole method, with no proxy anywhere in it:

1. Ask Roblox where the item you are wearing lives and download its bytes.
2. Find the entry in your cache that holds exactly those bytes.
3. Download the replacement's bytes and write them into that entry.
4. Roblox loads the first id, reads its cache, and gets the second item.

Step 2 is why nothing has to be reverse engineered: the entry is found by
what it already contains. The cost is that the item has to have been
downloaded at least once, so an id that was never loaded in game reports
``not_cached`` instead of being swapped.

Roblox has to be closed for any of it. A running client keeps its own
copy of the entries it has read and writes them back as it goes, so a
swap applied underneath it is overwritten within the session - which
looks, in game, like the item half loading or not changing at all. The
SQLite lock does not catch this on its own: the client leaves the
database unlocked between its own writes, so the write succeeds and is
then undone. Every run therefore refuses outright while the client is
open, and every entry written is read back before it is reported as
applied.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from ..utils import is_roblox_running, log_buffer
from .activity import swap_activity
from .roblox_api import AssetResolutionError
from .store import CacheLockedError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence
    from pathlib import Path

    from ..config import ReplacementRule
    from .activity import SwapActivity
    from .roblox_api import RobloxAssetClient
    from .store import CacheSlot, RobloxCache

__all__ = ['CacheSwapper', 'SwapOutcome', 'SwapResult', 'SwapStatus']


class SwapStatus(Enum):
    """What happened to one replacement rule."""

    APPLIED = 'applied'
    ALREADY_APPLIED = 'already_applied'
    NOT_CACHED = 'not_cached'
    FAILED = 'failed'


@dataclass(slots=True, frozen=True)
class SwapOutcome:
    """The result of applying a single rule."""

    rule_id: str
    label: str
    target_id: int
    replacement_id: int
    status: SwapStatus
    detail: str
    entry_key: bytes = b''
    written_body: bytes = b''
    original_body: bytes = b''

    @property
    def ok(self) -> bool:
        """Return True when the rule is in effect after this run."""
        return self.status in {SwapStatus.APPLIED, SwapStatus.ALREADY_APPLIED}


@dataclass(slots=True, frozen=True)
class SwapResult:
    """Everything one apply-run produced."""

    outcomes: Sequence[SwapOutcome]
    elapsed: float

    @property
    def applied(self) -> int:
        """Return how many rules are in effect."""
        return sum(1 for outcome in self.outcomes if outcome.ok)

    @property
    def not_cached(self) -> int:
        """Return how many rules need the item to be loaded in game first."""
        return sum(1 for o in self.outcomes if o.status is SwapStatus.NOT_CACHED)

    @property
    def failed(self) -> int:
        """Return how many rules could not be applied at all."""
        return sum(1 for o in self.outcomes if o.status is SwapStatus.FAILED)


class CacheSwapper:
    """Applies replacement rules by rewriting Roblox's cache entries."""

    def __init__(
        self,
        client: RobloxAssetClient,
        cache: RobloxCache,
        backup_dir: Path,
        activity: SwapActivity | None = None,
        *,
        protect: bool = True,
    ) -> None:
        self._client = client
        self._cache = cache
        self._backup_dir = backup_dir
        self._activity = activity if activity is not None else swap_activity
        self._protect = protect
        self._bodies: dict[int, bytes] = {}

    def _body_of(self, asset_id: int) -> bytes:
        """Return the bytes Roblox serves for *asset_id*, downloading once."""
        cached = self._bodies.get(asset_id)
        if cached is not None:
            return cached
        location = self._client.resolve(asset_id)
        body = self._client.download(location)
        self._bodies[asset_id] = body
        return body

    def forget_downloads(self) -> None:
        """Drop the downloaded bodies held for this session."""
        self._bodies.clear()

    def apply(
        self,
        rules: Iterable[ReplacementRule],
        *,
        progress: Callable[[str], None] | None = None,
    ) -> SwapResult:
        """Apply every enabled rule and report what became of each one."""
        started = time.monotonic()
        outcomes: list[SwapOutcome] = []

        wanted = [rule for rule in rules if rule.enabled and not rule.removes]
        if not wanted:
            return SwapResult(outcomes=(), elapsed=0.0)

        if is_roblox_running():
            detail = (
                'Roblox is open. The client rewrites its own cache as it runs, '
                'so close Roblox first and apply again.'
            )
            log_buffer.log('Swap', 'Refused: Roblox is open')
            return SwapResult(
                outcomes=[self._refused(rule, detail) for rule in wanted],
                elapsed=time.monotonic() - started,
            )

        try:
            self._cache.open(writable=True)
        except CacheLockedError as exc:
            detail = f'{exc}. Close Roblox and apply again.'
            log_buffer.log('Swap', detail)
            return SwapResult(
                outcomes=[self._refused(rule, detail) for rule in wanted],
                elapsed=time.monotonic() - started,
            )

        for rule in wanted:
            if progress is not None:
                progress(rule.label or str(rule.target_id))
            outcomes.append(self._apply_one(rule))

        elapsed = time.monotonic() - started
        result = SwapResult(outcomes=outcomes, elapsed=elapsed)
        log_buffer.log(
            'Swap',
            f'{result.applied} applied, {result.not_cached} waiting for a first load, '
            f'{result.failed} failed in {elapsed:.1f}s',
        )
        return result

    def _shield(self, slot: CacheSlot) -> str:
        """Put the written entry out of the client's reach, if it can be.

        A row in the database can be rewritten by anyone who can open it.
        A file cannot be written while Windows holds it read-only, and
        Roblox already keeps most of its entries as files, so a written
        entry is moved to one and locked. Whether the client works around
        that is what the watcher is there to find out.
        """
        if not self._protect:
            return ''
        try:
            moved = self._cache.move_to_file(slot)
        except (OSError, sqlite3.Error) as exc:
            log_buffer.log(
                'Swap', f'{slot.key_hex[:12]}: could not move the entry to a file: {exc}'
            )
            return ''
        path = moved.path
        if path is None:
            return ''
        return ' and locked read-only' if self._cache.set_read_only(path) else ''

    def _refused(self, rule: ReplacementRule, detail: str) -> SwapOutcome:
        """Report *rule* as failed before any work was done on it."""
        return self._record(
            SwapOutcome(
                rule_id=rule.rule_id,
                label=rule.label,
                target_id=rule.target_id,
                replacement_id=rule.replacement_id,
                status=SwapStatus.FAILED,
                detail=detail,
            )
        )

    def _record(self, outcome: SwapOutcome) -> SwapOutcome:
        """Report *outcome* to the activity page and return it unchanged."""
        self._activity.record(
            target_id=outcome.target_id,
            replacement_id=outcome.replacement_id,
            status=outcome.status.value,
            detail=outcome.detail,
            ok=outcome.ok,
            pending=outcome.status is SwapStatus.NOT_CACHED,
        )
        return outcome

    def _apply_one(self, rule: ReplacementRule) -> SwapOutcome:
        def outcome(
            status: SwapStatus,
            detail: str,
            *,
            key: bytes = b'',
            written: bytes = b'',
            original: bytes = b'',
        ) -> SwapOutcome:
            return self._record(
                SwapOutcome(
                    rule_id=rule.rule_id,
                    label=rule.label,
                    target_id=rule.target_id,
                    replacement_id=rule.replacement_id,
                    status=status,
                    detail=detail,
                    entry_key=key,
                    written_body=written,
                    original_body=original,
                )
            )

        try:
            replacement_body = self._body_of(rule.replacement_id)
        except AssetResolutionError as exc:
            log_buffer.log('Swap', f'{rule.replacement_id}: {exc}')
            return outcome(SwapStatus.FAILED, str(exc))

        slot = self._cache.find_by_body(replacement_body)
        if slot is not None:
            # The replacement's own bytes are already sitting in the slot
            # the target used: the swap from an earlier run is still live.
            return outcome(
                SwapStatus.ALREADY_APPLIED,
                f'{rule.target_id} already serves {rule.replacement_id}',
            )

        try:
            target_body = self._body_of(rule.target_id)
        except AssetResolutionError as exc:
            log_buffer.log('Swap', f'{rule.target_id}: {exc}')
            return outcome(SwapStatus.FAILED, str(exc))

        target_slot = self._cache.find_by_body(target_body)
        if target_slot is None:
            return outcome(
                SwapStatus.NOT_CACHED,
                f'{rule.target_id} is not in the Roblox cache yet; '
                f'join once wearing it, close Roblox and apply again',
            )

        try:
            self._cache.backup_slot(target_slot, self._backup_dir)
            written = self._cache.write_body(target_slot, replacement_body)
        except (OSError, CacheLockedError) as exc:
            log_buffer.log('Swap', f'{rule.target_id}: write failed: {exc}')
            return outcome(SwapStatus.FAILED, f'could not write the cache entry: {exc}')

        written_slot = self._cache.read_slot(
            target_slot.key, size=written, category=target_slot.category
        )
        if written_slot is None or written_slot.entry.body != replacement_body:
            held = 0 if written_slot is None else len(written_slot.entry.body)
            log_buffer.log(
                'Swap',
                f'{rule.target_id}: entry {target_slot.key_hex} did not keep the new bytes '
                f'({held} bytes found, {len(replacement_body)} expected)',
            )
            return outcome(
                SwapStatus.FAILED,
                'the cache did not keep the new bytes; close Roblox and apply again',
            )

        shielded = self._shield(written_slot)
        log_buffer.log(
            'Swap',
            f'{rule.target_id} -> {rule.replacement_id} written into cache entry '
            f'{target_slot.key_hex} ({written} bytes){shielded}',
        )
        return outcome(
            SwapStatus.APPLIED,
            f'{len(replacement_body)} bytes written into entry {target_slot.key_hex[:12]}',
            key=target_slot.key,
            written=replacement_body,
            original=target_body,
        )

    def restore_all(self) -> int:
        """Put every backed-up entry back and return how many were restored."""
        from .entry import EntryFormatError, parse_entry

        if not self._backup_dir.exists():
            return 0
        if is_roblox_running():
            log_buffer.log('Swap', 'Restore refused: Roblox is open')
            return 0
        self._cache.open(writable=True)
        restored = 0
        for backup in sorted(self._backup_dir.glob('*.rbxh')):
            try:
                raw = backup.read_bytes()
                entry = parse_entry(raw)
            except OSError, EntryFormatError:
                continue
            key = bytes.fromhex(backup.stem)
            self._cache.set_writable(self._cache.path_for(key))
            slot = self._cache.read_slot(key, size=len(raw), category=0)
            if slot is None:
                continue
            try:
                self._cache.write_body(slot, entry.body)
            except OSError:
                continue
            restored += 1
            backup.unlink(missing_ok=True)
        log_buffer.log('Swap', f'Restored {restored} cache entries to their original bytes')
        return restored
