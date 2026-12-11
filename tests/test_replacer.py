"""Batch rewriting."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from fleasen.config import DEFAULT_PROFILE_NAME, ReplacementRule
from fleasen.proxy.replacer import AssetReplacer, ReplacementEvent, normalize_asset_id

if TYPE_CHECKING:
    from fleasen.config import ConfigManager

_ORIGINAL = 1111111111
_SWAPPED = 2222222222
_GONE = 3333333333
_UNTOUCHED = 4444444444


def _batch(*asset_ids: object) -> bytes:
    return json.dumps(
        [
            {'assetId': asset_id, 'requestId': f'req-{index}'}
            for index, asset_id in enumerate(asset_ids)
        ]
    ).encode('utf-8')


def _entries(body: bytes) -> list[dict[str, Any]]:
    return json.loads(body)


@pytest.fixture
def replacer(config: ConfigManager) -> AssetReplacer:
    config.set_rules(
        DEFAULT_PROFILE_NAME,
        [
            ReplacementRule('a', 'swap', _ORIGINAL, _SWAPPED),
            ReplacementRule('b', 'remove', _GONE, 0),
        ],
    )
    return AssetReplacer(config)


@pytest.mark.parametrize(
    ('value', 'expected'),
    [(123, 123), ('123', 123), ('abc', None), (True, None), (None, None), (1.5, None)],
)
def test_normalize_asset_id(value: object, expected: int | None) -> None:
    assert normalize_asset_id(value) == expected


def test_an_asset_is_swapped(replacer: AssetReplacer) -> None:
    body = replacer.process_batch_request(_batch(_ORIGINAL, _UNTOUCHED))
    assert [entry['assetId'] for entry in _entries(body)] == [_SWAPPED, _UNTOUCHED]
    assert replacer.applied_count == 1


def test_a_string_id_is_swapped_and_stays_a_string(replacer: AssetReplacer) -> None:
    body = replacer.process_batch_request(_batch(str(_ORIGINAL)))
    assert [entry['assetId'] for entry in _entries(body)] == [str(_SWAPPED)]


def test_request_ids_are_preserved(replacer: AssetReplacer) -> None:
    body = replacer.process_batch_request(_batch(_ORIGINAL, _UNTOUCHED))
    assert [entry['requestId'] for entry in _entries(body)] == ['req-0', 'req-1']


def test_an_asset_is_removed(replacer: AssetReplacer) -> None:
    body = replacer.process_batch_request(_batch(_GONE, _UNTOUCHED))
    assert [entry['assetId'] for entry in _entries(body)] == [_UNTOUCHED]
    assert replacer.removed_count == 1


def test_a_batch_can_be_emptied(replacer: AssetReplacer) -> None:
    body = replacer.process_batch_request(_batch(_GONE))
    assert _entries(body) == []


def test_an_unmatched_batch_is_returned_byte_for_byte(replacer: AssetReplacer) -> None:
    original = _batch(_UNTOUCHED)
    assert replacer.process_batch_request(original) is original


def test_a_batch_is_untouched_without_rules(config: ConfigManager) -> None:
    original = _batch(_ORIGINAL)
    assert AssetReplacer(config).process_batch_request(original) is original


def test_broken_json_is_passed_through(replacer: AssetReplacer) -> None:
    original = b'{not json'
    assert replacer.process_batch_request(original) is original


def test_an_empty_body_is_passed_through(replacer: AssetReplacer) -> None:
    assert replacer.process_batch_request(b'') == b''


def test_a_json_object_is_passed_through(replacer: AssetReplacer) -> None:
    original = b'{"assetId": 1111111111}'
    assert replacer.process_batch_request(original) is original


def test_junk_entries_survive_a_rewrite(replacer: AssetReplacer) -> None:
    original = json.dumps([{'assetId': _ORIGINAL}, 'junk', 42, None]).encode('utf-8')
    entries = _entries(replacer.process_batch_request(original))
    assert entries[0]['assetId'] == _SWAPPED
    assert entries[1:] == ['junk', 42, None]


def test_a_disabled_rule_does_nothing(config: ConfigManager) -> None:
    config.set_rules(
        DEFAULT_PROFILE_NAME,
        [ReplacementRule('a', 'swap', _ORIGINAL, _SWAPPED, enabled=False)],
    )
    original = _batch(_ORIGINAL)
    assert AssetReplacer(config).process_batch_request(original) is original


def test_rule_changes_are_picked_up_without_a_restart(
    config: ConfigManager, replacer: AssetReplacer
) -> None:
    config.set_rules(
        DEFAULT_PROFILE_NAME,
        [ReplacementRule('c', 'other', _UNTOUCHED, _SWAPPED)],
    )
    body = replacer.process_batch_request(_batch(_ORIGINAL, _UNTOUCHED))
    assert [entry['assetId'] for entry in _entries(body)] == [_ORIGINAL, _SWAPPED]


def test_activity_is_recorded_and_reported(replacer: AssetReplacer) -> None:
    seen: list[ReplacementEvent] = []
    replacer.add_listener(seen.append)
    replacer.process_batch_request(_batch(_ORIGINAL, _GONE))

    assert [(event.target_id, event.replacement_id) for event in seen] == [
        (_GONE, 0),
        (_ORIGINAL, _SWAPPED),
    ]
    assert seen[0].removed is True
    assert seen[1].removed is False
    assert len(replacer.recent_activity()) == 2

    replacer.remove_listener(seen.append)


def test_a_failing_listener_does_not_break_interception(replacer: AssetReplacer) -> None:
    def explode(_event: ReplacementEvent) -> None:
        raise RuntimeError('boom')

    replacer.add_listener(explode)
    body = replacer.process_batch_request(_batch(_ORIGINAL))
    assert [entry['assetId'] for entry in _entries(body)] == [_SWAPPED]


def test_reset_clears_the_counters(replacer: AssetReplacer) -> None:
    replacer.process_batch_request(_batch(_ORIGINAL, _GONE))
    replacer.reset('test')
    assert replacer.applied_count == 0
    assert replacer.removed_count == 0
    assert replacer.recent_activity() == []


# Interception health


def _bare_proxy(*, tunnel_only: bool = False) -> Any:
    """Return a proxy instance with only the interception-health state set."""
    import ssl

    from fleasen.proxy import server

    proxy = server.ReplacerProxy.__new__(server.ReplacerProxy)
    proxy._mitm_connects = {}
    proxy._mitm_sessions = {}
    proxy._mitm_aborts = {}
    proxy._idle_sessions = {}
    proxy._mitm_bypassed = set()
    proxy._tunnel_only = tunnel_only
    proxy._on_upstream_connect_failure = None
    proxy._local_tls_max_version = server.PROXY_TLS_MAX_VERSION
    proxy._server_ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    proxy._host_ssl_ctxs = {}
    return proxy


def test_refused_handshakes_first_lower_the_tls_ceiling() -> None:
    from fleasen.proxy import server

    proxy = _bare_proxy()
    host = 'assetdelivery.roblox.com'
    for _ in range(server._MITM_ABORT_LIMIT):
        proxy._note_mitm_abort(host, 'reset')

    assert proxy._local_tls_max_version == server.PROXY_TLS_FALLBACK_VERSION
    assert host not in proxy._mitm_bypassed
    assert proxy._mitm_aborts[host] == 0


def test_a_host_is_tunnelled_once_both_tls_profiles_fail() -> None:
    from fleasen.proxy import server

    proxy = _bare_proxy()
    host = 'assetdelivery.roblox.com'
    for _ in range(server._MITM_ABORT_LIMIT * 2):
        proxy._note_mitm_abort(host, 'reset')

    assert host in proxy._mitm_bypassed
    assert proxy.mitm_report()[host]['bypassed'] is True


def test_the_health_report_counts_sessions_and_aborts() -> None:
    proxy = _bare_proxy()
    proxy._mitm_connects['fts.rbxcdn.com'] = 4
    proxy._mitm_sessions['fts.rbxcdn.com'] = 3
    assert proxy.mitm_report()['fts.rbxcdn.com'] == {
        'connects': 4,
        'sessions': 3,
        'aborts': 0,
        'idle_sessions': 0,
        'bypassed': False,
    }


def test_an_idle_session_is_counted_apart_from_a_refused_one() -> None:
    """A trusted handshake that carries no request is not a certificate problem."""
    proxy = _bare_proxy()
    host = 'assetdelivery.roblox.com'

    proxy._note_idle_session(host)
    proxy._note_idle_session(host)
    report = proxy.mitm_report()

    assert report[host]['idle_sessions'] == 2
    assert report[host]['aborts'] == 0
    assert report[host]['bypassed'] is False


def test_tunnel_only_mode_reports_every_host_as_bypassed() -> None:
    proxy = _bare_proxy(tunnel_only=True)
    proxy._note_idle_session('fts.rbxcdn.com')

    assert proxy.mitm_report()['fts.rbxcdn.com']['bypassed'] is True
