"""Tests for the connection tracer and the diagnostic report."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from fleasen import diagnostics
from fleasen.proxy import trace as trace_module
from fleasen.proxy.trace import ProxyTracer

if TYPE_CHECKING:
    from fleasen.config import ConfigManager


def test_a_connection_records_every_phase_it_reaches() -> None:
    tracer = ProxyTracer()
    trace = tracer.begin('assetdelivery.roblox.com', 443)
    trace.step('connect', 'CONNECT #1')
    trace.step('handshake')
    trace.step('tls', 'TLSv1.3')
    trace.finish('session finished normally')

    phases = [event.phase for event in trace.events]
    assert phases == ['accepted', 'connect', 'handshake', 'tls', 'closed']
    assert trace.outcome == 'session finished normally'
    assert tracer.live() == []
    assert tracer.recent()[-1] is trace


def test_a_connection_that_stops_moving_is_reported_once() -> None:
    tracer = ProxyTracer()
    trace = tracer.begin('assetdelivery.roblox.com', 443)
    trace.step('handshake')

    assert tracer.stalled() == []

    # Backdate the phase instead of sleeping through the real stall window.
    trace.phase_since = time.monotonic() - (trace_module.STALL_SECONDS + 1.0)
    assert [item.conn_id for item in tracer.stalled()] == [trace.conn_id]
    # Reported once; the repeat window has not elapsed.
    assert tracer.stalled() == []


def test_a_phase_change_clears_the_stall_report() -> None:
    tracer = ProxyTracer()
    trace = tracer.begin('fts.rbxcdn.com', 443)
    trace.phase_since = time.monotonic() - (trace_module.STALL_SECONDS + 1.0)
    assert tracer.stalled()

    trace.step('tls', 'TLSv1.3')
    assert not trace.stall_reported_at
    assert tracer.stalled() == []


def test_live_phases_group_by_host_and_phase() -> None:
    tracer = ProxyTracer()
    first = tracer.begin('assetdelivery.roblox.com', 443)
    first.step('handshake')
    second = tracer.begin('assetdelivery.roblox.com', 443)
    second.step('handshake')
    third = tracer.begin('fts.rbxcdn.com', 443)
    third.step('tls')

    assert tracer.live_phases() == {
        'assetdelivery.roblox.com/handshake': 2,
        'fts.rbxcdn.com/tls': 1,
    }


def test_the_snapshot_names_the_host_the_phase_and_the_health() -> None:
    tracer = ProxyTracer()
    tracer.set_health(
        {
            'assetdelivery.roblox.com': {
                'connects': 50,
                'sessions': 0,
                'aborts': 1,
                'bypassed': False,
            }
        }
    )
    live = tracer.begin('assetdelivery.roblox.com', 443)
    live.step('handshake', 'waiting for the client hello')
    closed = tracer.begin('fts.rbxcdn.com', 443)
    closed.finish('tunnel closed')

    text = tracer.snapshot()
    assert 'connects=50' in text
    assert 'sessions=0' in text
    assert 'assetdelivery.roblox.com/handshake: 1' in text
    assert 'waiting for the client hello' in text
    assert 'tunnel closed' in text


def test_verbose_logging_only_writes_while_it_is_on() -> None:
    from fleasen.utils import log_buffer

    tracer = ProxyTracer()
    trace = tracer.begin('assetdelivery.roblox.com', 443)
    before = len(log_buffer.get_all())
    trace.step('handshake')
    assert len(log_buffer.get_all()) == before

    tracer.set_enabled(True)
    trace.step('tls', 'TLSv1.3')
    written = log_buffer.get_all()[before:]
    assert any('tls' in line and 'TLSv1.3' in line for line in written)
    tracer.set_enabled(False)


def test_the_report_carries_settings_rules_certificates_and_connections(
    config: ConfigManager,
) -> None:
    config.debug_logging = True
    report = diagnostics.build_report(config)

    for section in (
        'SETTINGS',
        'REPLACEMENT RULES',
        'ROBLOX CERTIFICATE BUNDLES',
        'PROXY CONNECTIONS',
        'LOG',
    ):
        assert section in report
    assert 'debug_logging = True' in report
    assert 'window_geometry' not in report


def test_the_report_is_written_next_to_the_log(config: ConfigManager) -> None:
    target = diagnostics.save_report(config)
    assert target.exists()
    assert target.name.startswith(diagnostics.REPORT_PREFIX)
    assert 'FleaSEN diagnostic report' in target.read_text(encoding='utf-8')
