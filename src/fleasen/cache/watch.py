"""Watch the entries a run wrote, and record what becomes of them.

Every swap applied so far has come back undone: the client puts the
original bytes back during the session, whether FleaSEN wrote them with
Roblox open or closed. Nothing on this machine says *when* that happens,
and the answer decides what can be done about it, so this module keeps
looking at the entries while Roblox runs and writes down the moment they
stop being ours.

It only reads. The database is opened for each look and closed again, so
the client is never kept waiting on it.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from itertools import starmap
from typing import TYPE_CHECKING, Final

from ..utils import is_roblox_running, log_buffer

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from .store import RobloxCache

__all__ = ['EntryWatcher', 'WatchedEntry']

_POLL_SECONDS: Final = 2.0
# Long enough to cover joining a game and loading an avatar.
_MAX_SECONDS: Final = 15 * 60


@dataclass(slots=True)
class WatchedEntry:
    """One written entry and what has become of it."""

    key: bytes
    expected: bytes
    lost_after: float | None = None
    restored_to_original: bool = False

    @property
    def key_hex(self) -> str:
        """Return the key as Roblox names it on disk."""
        return self.key.hex()


class EntryWatcher:
    """Follows written entries in the background while Roblox runs."""

    def __init__(
        self,
        cache_factory: Callable[[], RobloxCache],
        *,
        poll_seconds: float = _POLL_SECONDS,
        max_seconds: float = _MAX_SECONDS,
    ) -> None:
        self._cache_factory = cache_factory
        self._poll = poll_seconds
        self._max = max_seconds
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._entries: list[WatchedEntry] = []
        self._lock = threading.Lock()

    @property
    def entries(self) -> list[WatchedEntry]:
        """Return the entries being followed, as they stand."""
        with self._lock:
            return list(self._entries)

    def start(self, written: Mapping[bytes, bytes], originals: Mapping[bytes, bytes]) -> None:
        """Begin following *written*, keyed by cache key, against *originals*."""
        self.stop()
        if not written:
            return
        with self._lock:
            self._entries = list(starmap(WatchedEntry, written.items()))
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            args=(dict(originals),),
            name='fleasen-entry-watch',
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop following, without waiting for the next look."""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._thread = None

    def _run(self, originals: dict[bytes, bytes]) -> None:
        started = time.monotonic()
        seen_running = False
        while not self._stop.wait(self._poll):
            elapsed = time.monotonic() - started
            if elapsed > self._max:
                log_buffer.log('Watch', 'Stopped looking after 15 minutes')
                return
            running = is_roblox_running()
            seen_running = seen_running or running
            if not self._look(originals, elapsed=elapsed, running=running):
                return
            if seen_running and not running:
                self._report_survivors(elapsed)
                return

    def _look(self, originals: dict[bytes, bytes], *, elapsed: float, running: bool) -> bool:
        """Read every watched entry once. Return False when there is no more to do."""
        cache = self._cache_factory()
        try:
            cache.open()
        except Exception:
            return True
        try:
            pending = 0
            for entry in self.entries:
                if entry.lost_after is not None:
                    continue
                slot = cache.read_slot(entry.key, size=0, category=0)
                body = slot.entry.body if slot is not None else b''
                if body == entry.expected:
                    pending += 1
                    continue
                entry.lost_after = elapsed
                entry.restored_to_original = body == originals.get(entry.key)
                self._mark(entry)
                what = (
                    'the original bytes are back'
                    if entry.restored_to_original
                    else f'it now holds {len(body)} other bytes'
                )
                where = 'while Roblox was running' if running else 'with Roblox closed'
                log_buffer.log(
                    'Watch',
                    f'{entry.key_hex[:12]}: lost after {elapsed:.0f}s {where}; {what}',
                )
        finally:
            cache.close()
        return pending > 0

    def _mark(self, changed: WatchedEntry) -> None:
        with self._lock:
            for entry in self._entries:
                if entry.key == changed.key:
                    entry.lost_after = changed.lost_after
                    entry.restored_to_original = changed.restored_to_original

    def _report_survivors(self, elapsed: float) -> None:
        held = [entry for entry in self.entries if entry.lost_after is None]
        if held:
            names = ', '.join(entry.key_hex[:12] for entry in held)
            log_buffer.log(
                'Watch',
                f'{len(held)} entries survived the whole session ({elapsed:.0f}s): {names}',
            )
