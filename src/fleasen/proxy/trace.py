"""Per-connection tracing, so a stalled Roblox session stops being invisible.

Nothing here touches the wire. Every connection the explicit proxy accepts
gets a :class:`ConnectionTrace`, and each step it reaches is stamped with a
phase name and a timestamp. A watchdog then reports the connections that stop
moving.

That distinction is the whole point: a refused handshake, a client that opens a
tunnel and never speaks, and an upstream that accepts a request and never
answers all look identical in a log that only records failures, because none of
them raises anything. They look completely different in a log that records
where each connection is sitting right now.
"""

from __future__ import annotations

import itertools
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    'FINISHED_HISTORY',
    'STALL_REPEAT_SECONDS',
    'STALL_SECONDS',
    'ConnectionTrace',
    'ProxyTracer',
    'TraceEvent',
    'tracer',
]

# A connection that has not changed phase in this long is reported as stuck.
STALL_SECONDS: Final = 8.0
# How long before the same stuck connection is reported again.
STALL_REPEAT_SECONDS: Final = 30.0
# How many finished connections are kept for the diagnostic report.
FINISHED_HISTORY: Final = 300


@dataclass(slots=True)
class TraceEvent:
    """One phase change inside a connection."""

    at: float
    phase: str
    detail: str

    def describe(self, origin: float) -> str:
        """Return the event as one aligned line, relative to *origin*."""
        line = f'{self.at - origin:7.2f}s  {self.phase}'
        return f'{line}  {self.detail}' if self.detail else line


@dataclass(slots=True)
class ConnectionTrace:
    """The live state of a single proxied connection."""

    conn_id: int
    host: str
    port: int
    started: float
    owner: ProxyTracer
    phase: str = 'accepted'
    phase_since: float = 0.0
    events: list[TraceEvent] = field(default_factory=list)
    requests: int = 0
    finished_at: float | None = None
    outcome: str = ''
    stall_reported_at: float = 0.0

    def __post_init__(self) -> None:
        if not self.phase_since:
            self.phase_since = self.started
        self.events.append(TraceEvent(self.started, self.phase, ''))

    @property
    def label(self) -> str:
        """Return the short identifier used in log lines."""
        return f'#{self.conn_id} {self.host}'

    @property
    def age(self) -> float:
        """Return how long the connection has existed, in seconds."""
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return end - self.started

    @property
    def stuck_for(self) -> float:
        """Return how long the connection has been in its current phase."""
        return time.monotonic() - self.phase_since

    def step(self, phase: str, detail: str = '') -> None:
        """Move the connection to *phase* and record the moment."""
        now = time.monotonic()
        self.phase = phase
        self.phase_since = now
        self.stall_reported_at = 0.0
        self.events.append(TraceEvent(now, phase, detail))
        self.owner.verbose_log(f'{self.label} {phase}' + (f' {detail}' if detail else ''))

    def note(self, detail: str) -> None:
        """Record *detail* without changing the phase."""
        self.events.append(TraceEvent(time.monotonic(), self.phase, detail))
        self.owner.verbose_log(f'{self.label} {self.phase} {detail}')

    def finish(self, outcome: str) -> None:
        """Close the trace with *outcome* and move it into the history."""
        if self.finished_at is not None:
            return
        self.finished_at = time.monotonic()
        self.outcome = outcome
        self.events.append(TraceEvent(self.finished_at, 'closed', outcome))
        self.owner.retire(self)

    def describe(self) -> str:
        """Return the full phase timeline of this connection as text."""
        state = self.outcome if self.finished_at is not None else f'live in {self.phase}'
        header = f'{self.label}:{self.port} age={self.age:.1f}s requests={self.requests} {state}'
        lines = [header]
        lines.extend(f'    {event.describe(self.started)}' for event in self.events)
        return '\n'.join(lines)


class ProxyTracer:
    """Registry of live and recent connections, shared by the proxy and the UI.

    The proxy runs on its own thread while the dashboard reads from the Qt
    thread, so every access takes the lock. Recording a phase is a list append;
    it stays on in normal runs, and only the extra log line is gated behind
    :attr:`enabled`.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._live: dict[int, ConnectionTrace] = {}
        self._finished: deque[ConnectionTrace] = deque(maxlen=FINISHED_HISTORY)
        self._enabled = False
        self._health: dict[str, dict[str, int | bool]] = {}

    @property
    def enabled(self) -> bool:
        """Whether every phase change is written to the log."""
        return self._enabled

    def set_enabled(self, value: bool) -> None:
        """Turn verbose per-connection logging on or off."""
        value = bool(value)
        if value == self._enabled:
            return
        self._enabled = value
        from ..utils import log_buffer

        log_buffer.log('Debug', f'Verbose connection logging {"ON" if value else "OFF"}')

    def verbose_log(self, message: str) -> None:
        """Write *message* to the log only while verbose logging is on."""
        if not self._enabled:
            return
        from ..utils import log_buffer

        log_buffer.log('Debug', message)

    def begin(self, host: str, port: int) -> ConnectionTrace:
        """Start tracing a newly accepted connection to *host*."""
        with self._lock:
            trace = ConnectionTrace(
                conn_id=next(self._ids),
                host=host,
                port=port,
                started=time.monotonic(),
                owner=self,
            )
            self._live[trace.conn_id] = trace
            return trace

    def retire(self, trace: ConnectionTrace) -> None:
        """Move a finished *trace* out of the live set."""
        with self._lock:
            self._live.pop(trace.conn_id, None)
            self._finished.append(trace)

    def stalled(self) -> list[ConnectionTrace]:
        """Return the live connections that are overdue for a phase change."""
        now = time.monotonic()
        with self._lock:
            candidates = list(self._live.values())
        stuck: list[ConnectionTrace] = []
        for trace in candidates:
            if now - trace.phase_since < STALL_SECONDS:
                continue
            if trace.stall_reported_at and now - trace.stall_reported_at < STALL_REPEAT_SECONDS:
                continue
            trace.stall_reported_at = now
            stuck.append(trace)
        return stuck

    def live(self) -> list[ConnectionTrace]:
        """Return every connection still open, oldest first."""
        with self._lock:
            return sorted(self._live.values(), key=lambda trace: trace.started)

    def recent(self, limit: int = 40) -> list[ConnectionTrace]:
        """Return the most recently closed connections, newest last."""
        with self._lock:
            items = list(self._finished)
        return items[-limit:]

    def live_phases(self) -> dict[str, int]:
        """Return how many live connections sit in each phase."""
        counts: dict[str, int] = {}
        for trace in self.live():
            key = f'{trace.host}/{trace.phase}'
            counts[key] = counts.get(key, 0) + 1
        return counts

    def set_health(self, report: Mapping[str, Mapping[str, int | bool]]) -> None:
        """Store the proxy's per-host interception counters."""
        with self._lock:
            self._health = {host: dict(values) for host, values in report.items()}

    def health(self) -> dict[str, dict[str, int | bool]]:
        """Return the last stored per-host interception counters."""
        with self._lock:
            return {host: dict(values) for host, values in self._health.items()}

    def reset(self) -> None:
        """Forget every trace, for a proxy restart."""
        with self._lock:
            self._live.clear()
            self._finished.clear()
            self._health.clear()

    def snapshot(self, *, recent_limit: int = 25) -> str:
        """Return a text report of interception health and connection state."""
        lines: list[str] = []
        health = self.health()
        lines.append('-- interception per host --')
        if not health:
            lines.append('  (no connection reached the proxy)')
        for host, values in sorted(health.items()):
            lines.append(
                f'  {host}: connects={values.get("connects", 0)} '
                f'sessions={values.get("sessions", 0)} '
                f'aborts={values.get("aborts", 0)} '
                f'bypassed={"yes" if values.get("bypassed") else "no"}'
            )

        phases = self.live_phases()
        lines.extend(('', '-- live connections by phase --'))
        if not phases:
            lines.append('  (none)')
        for key, count in sorted(phases.items(), key=lambda item: (-item[1], item[0])):
            lines.append(f'  {key}: {count}')

        live = self.live()
        lines.extend(('', f'-- live connection timelines ({len(live)}) --'))
        if not live:
            lines.append('  (none)')
        lines.extend(trace.describe() for trace in live[:recent_limit])

        finished = self.recent(recent_limit)
        lines.extend(('', f'-- last {len(finished)} closed connections --'))
        if not finished:
            lines.append('  (none)')
        lines.extend(trace.describe() for trace in finished)
        return '\n'.join(lines)


# Global tracer, shared by the proxy thread and the dashboard.
tracer = ProxyTracer()
