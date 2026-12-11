"""What the cache replacer did, kept in memory for the activity page.

The swapper runs on a worker thread and the window reads from the Qt
thread, so every record goes through a lock and listeners are called
without holding it.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from ..utils import log_buffer

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

__all__ = ['SwapActivity', 'SwapRecord', 'swap_activity']

_MAX_RECORDS: Final = 200


@dataclass(slots=True, frozen=True)
class SwapRecord:
    """One rule's outcome, as the interface shows it.

    Attributes
    ----------
    timestamp
        Unix time the outcome was recorded.
    target_id
        The asset the user is wearing.
    replacement_id
        The asset written in its place.
    status
        The :class:`~fleasen.cache.swapper.SwapStatus` value, as text.
    detail
        A human-readable line explaining the status.
    ok
        Whether the rule is in effect after this run.
    """

    timestamp: float
    target_id: int
    replacement_id: int
    status: str
    detail: str
    ok: bool


class SwapActivity:
    """Counters and a rolling list of what the swapper produced."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._records: deque[SwapRecord] = deque(maxlen=_MAX_RECORDS)
        self._applied = 0
        self._pending = 0
        self._failed = 0
        self._last_run: float | None = None
        self._listeners: list[Callable[[SwapRecord], None]] = []

    # Listeners

    def add_listener(self, listener: Callable[[SwapRecord], None]) -> None:
        """Call *listener* with every record from now on."""
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def remove_listener(self, listener: Callable[[SwapRecord], None]) -> None:
        """Stop calling *listener*."""
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    # Recording

    def record(
        self,
        *,
        target_id: int,
        replacement_id: int,
        status: str,
        detail: str,
        ok: bool,
        pending: bool = False,
    ) -> SwapRecord:
        """Store one outcome and hand it to every listener."""
        entry = SwapRecord(
            timestamp=time.time(),
            target_id=target_id,
            replacement_id=replacement_id,
            status=status,
            detail=detail,
            ok=ok,
        )
        with self._lock:
            self._records.append(entry)
            self._last_run = entry.timestamp
            if ok:
                self._applied += 1
            elif pending:
                self._pending += 1
            else:
                self._failed += 1
            listeners = list(self._listeners)

        for listener in listeners:
            try:
                listener(entry)
            except Exception as exc:
                log_buffer.log('Swap', f'Activity listener failed: {exc}')
        return entry

    # Reading

    @property
    def applied_count(self) -> int:
        """How many rules have taken effect since the counters were cleared."""
        with self._lock:
            return self._applied

    @property
    def pending_count(self) -> int:
        """How many rules still need the worn item to be cached once."""
        with self._lock:
            return self._pending

    @property
    def failed_count(self) -> int:
        """How many rules could not be applied."""
        with self._lock:
            return self._failed

    @property
    def last_run(self) -> float | None:
        """When the last outcome was recorded, or ``None``."""
        with self._lock:
            return self._last_run

    def recent(self) -> Sequence[SwapRecord]:
        """Return the stored records, oldest first."""
        with self._lock:
            return tuple(self._records)

    def reset(self, reason: str = '') -> None:
        """Clear the counters and the record list."""
        with self._lock:
            self._records.clear()
            self._applied = 0
            self._pending = 0
            self._failed = 0
            self._last_run = None
        log_buffer.log('Swap', f'Activity counters cleared{f": {reason}" if reason else ""}')


swap_activity = SwapActivity()
