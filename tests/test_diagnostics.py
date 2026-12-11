"""Tests for the swap activity recorder and the diagnostic report."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fleasen import diagnostics
from fleasen.cache import SwapActivity

if TYPE_CHECKING:
    from fleasen.config import ConfigManager


def test_an_applied_swap_counts_as_applied() -> None:
    activity = SwapActivity()
    activity.record(
        target_id=1111111111,
        replacement_id=2222222222,
        status='applied',
        detail='7102 bytes written',
        ok=True,
    )

    assert activity.applied_count == 1
    assert activity.pending_count == 0
    assert activity.failed_count == 0
    assert [record.target_id for record in activity.recent()] == [1111111111]
    assert activity.last_run is not None


def test_a_rule_waiting_for_a_first_load_is_not_a_failure() -> None:
    activity = SwapActivity()
    activity.record(
        target_id=1111111111,
        replacement_id=2222222222,
        status='not_cached',
        detail='join once wearing it',
        ok=False,
        pending=True,
    )

    assert activity.pending_count == 1
    assert activity.failed_count == 0


def test_a_failed_rule_is_counted_as_one() -> None:
    activity = SwapActivity()
    activity.record(
        target_id=1111111111,
        replacement_id=2222222222,
        status='failed',
        detail='401 from roblox.com',
        ok=False,
    )

    assert activity.failed_count == 1
    assert activity.applied_count == 0


def test_a_listener_sees_every_record_and_can_detach() -> None:
    activity = SwapActivity()
    seen = []
    activity.add_listener(seen.append)
    activity.record(
        target_id=1,
        replacement_id=2,
        status='applied',
        detail='',
        ok=True,
    )
    activity.remove_listener(seen.append)
    activity.record(
        target_id=3,
        replacement_id=4,
        status='applied',
        detail='',
        ok=True,
    )

    assert [record.target_id for record in seen] == [1]


def test_a_listener_that_raises_does_not_stop_the_run() -> None:
    activity = SwapActivity()

    def angry(_record) -> None:
        raise RuntimeError('no')

    activity.add_listener(angry)
    activity.record(
        target_id=1,
        replacement_id=2,
        status='applied',
        detail='',
        ok=True,
    )

    assert activity.applied_count == 1


def test_resetting_clears_the_counters_and_the_records() -> None:
    activity = SwapActivity()
    activity.record(
        target_id=1,
        replacement_id=2,
        status='applied',
        detail='',
        ok=True,
    )
    activity.reset('test')

    assert activity.applied_count == 0
    assert activity.recent() == ()
    assert activity.last_run is None


def test_the_report_carries_settings_rules_and_the_cache(config: ConfigManager) -> None:
    config.snow_enabled = False
    report = diagnostics.build_report(config)

    for section in ('SETTINGS', 'REPLACEMENT RULES', 'ROBLOX CACHE', 'LOG'):
        assert section in report
    assert 'snow_enabled = False' in report
    assert 'Storage database:' in report
    assert 'window_geometry' not in report


def test_the_report_never_mentions_the_session_cookie(config: ConfigManager) -> None:
    report = diagnostics.build_report(config)
    assert 'ROBLOSECURITY' not in report
    assert 'cookie' not in report.casefold()


def test_the_report_is_written_next_to_the_log(config: ConfigManager) -> None:
    target = diagnostics.save_report(config)
    assert target.exists()
    assert target.name.startswith(diagnostics.REPORT_PREFIX)
    assert 'FleaSEN diagnostic report' in target.read_text(encoding='utf-8')
