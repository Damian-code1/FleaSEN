"""The cache-based replacer: entry format, store and swapper."""

from __future__ import annotations

import os
import sqlite3
import struct
import time
from typing import TYPE_CHECKING

import pytest

from fleasen.cache import (
    CacheEntry,
    CacheSlot,
    EntryFormatError,
    RobloxCache,
    parse_entry,
)
from fleasen.cache.activity import SwapActivity
from fleasen.cache.entry import ENTRY_MAGIC
from fleasen.cache.roblox_api import AssetLocation
from fleasen.cache.swapper import CacheSwapper
from fleasen.config import ReplacementRule

if TYPE_CHECKING:
    from pathlib import Path


def _entry(body: bytes, *, url: str = '', headers: bytes = b'') -> CacheEntry:
    return CacheEntry(
        version=2,
        url=url,
        status=200,
        headers=headers,
        body=body,
        unknown_third=0,
        checksum=0xDEADBEEF,
        unknown_sixth=0,
    )


def _make_cache(tmp_path: Path) -> RobloxCache:
    db_path = tmp_path / 'rbx-storage.db'
    store_dir = tmp_path / 'rbx-storage'
    store_dir.mkdir()
    connection = sqlite3.connect(db_path)
    connection.execute(
        'create table files (id BLOB PRIMARY KEY NOT NULL, content BLOB, '
        'size INTEGER DEFAULT 0 NOT NULL, hits INTEGER DEFAULT 0 NOT NULL, '
        'atime INTEGER DEFAULT 0 NOT NULL, category INTEGER DEFAULT 0 NOT NULL, '
        'score INTEGER DEFAULT 0 NOT NULL, ttl INTEGER DEFAULT 0 NOT NULL)'
    )
    connection.commit()
    connection.close()
    return RobloxCache(db_path, store_dir)


def _reopen(cache: RobloxCache) -> RobloxCache:
    """Return a second handle to the same cache, as the watcher opens one."""
    return RobloxCache(cache.db_path, cache.store_dir)


def _insert(cache: RobloxCache, key: bytes, entry: CacheEntry, *, inline: bool) -> None:
    raw = entry.to_bytes()
    connection = sqlite3.connect(cache.db_path)
    if inline:
        connection.execute(
            'insert into files (id, content, size, category) values (?, ?, ?, 10)',
            (sqlite3.Binary(key), sqlite3.Binary(raw), len(raw)),
        )
    else:
        path = cache.path_for(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        connection.execute(
            'insert into files (id, content, size, category) values (?, NULL, ?, 10)',
            (sqlite3.Binary(key), len(raw)),
        )
    connection.commit()
    connection.close()


# Entry format


def test_an_entry_survives_a_round_trip_byte_for_byte() -> None:
    entry = _entry(
        b'\x89PNG\r\n\x1a\n' + bytes(range(256)), url='https://example/x', headers=b'a: b\r\n'
    )
    assert parse_entry(entry.to_bytes()) == entry
    assert parse_entry(entry.to_bytes()).to_bytes() == entry.to_bytes()


def test_the_declared_body_length_follows_the_body() -> None:
    raw = _entry(b'0123456789').to_bytes()
    url_len = struct.unpack_from('<I', raw, 8)[0]
    body_len = struct.unpack_from('<I', raw, 12 + url_len + 1 + 12)[0]
    assert body_len == 10
    assert parse_entry(raw).total_size == len(raw)


def test_replacing_the_body_keeps_every_other_field() -> None:
    original = _entry(b'old body', url='https://example/x', headers=b'h: v\r\n')
    swapped = original.with_body(b'a much longer new body')

    assert swapped.body == b'a much longer new body'
    assert swapped.url == original.url
    assert swapped.status == original.status
    assert swapped.headers == original.headers
    assert swapped.checksum == original.checksum
    assert parse_entry(swapped.to_bytes()).body == b'a much longer new body'


@pytest.mark.parametrize(
    'raw',
    [
        b'',
        b'RBX',
        b'NOPE\x02\x00\x00\x00\x00\x00\x00\x00',
        ENTRY_MAGIC + b'\x02\x00\x00\x00\xff\xff\x00\x00',
    ],
)
def test_a_blob_that_is_not_an_entry_is_refused(raw: bytes) -> None:
    with pytest.raises(EntryFormatError):
        parse_entry(raw)


# Store


def test_an_entry_is_found_by_the_bytes_it_holds(tmp_path: Path) -> None:
    cache = _make_cache(tmp_path)
    body = b'the exact bytes of an asset' * 7
    key = bytes.fromhex('11' * 16)
    _insert(cache, key, _entry(body), inline=True)

    cache.open()
    slot = cache.find_by_body(body)
    assert slot is not None
    assert slot.key == key
    assert cache.find_by_body(b'different bytes entirely') is None
    cache.close()


def test_writing_a_body_updates_the_inline_entry_and_its_size(tmp_path: Path) -> None:
    cache = _make_cache(tmp_path)
    key = bytes.fromhex('22' * 16)
    _insert(cache, key, _entry(b'short'), inline=True)

    cache.open(writable=True)
    slot = cache.find_by_body(b'short')
    assert slot is not None
    written = cache.write_body(slot, b'a considerably longer replacement body')
    cache.close()

    cache.open()
    row = cache.connection.execute(
        'select size, length(content) from files where id = ?', (key,)
    ).fetchone()
    assert int(row[0]) == written
    assert int(row[1]) == written
    reread = cache.read_slot(key, size=written, category=10)
    assert reread is not None
    assert reread.entry.body == b'a considerably longer replacement body'
    cache.close()


def test_writing_a_body_updates_a_file_resident_entry(tmp_path: Path) -> None:
    cache = _make_cache(tmp_path)
    key = bytes.fromhex('33' * 16)
    _insert(cache, key, _entry(b'original file body'), inline=False)

    cache.open(writable=True)
    slot = cache.find_by_body(b'original file body')
    assert slot is not None
    assert slot.inline is False
    cache.write_body(slot, b'new file body')
    cache.close()

    path = cache.path_for(key)
    assert parse_entry(path.read_bytes()).body == b'new file body'
    assert not list(path.parent.glob('*.fleasen-tmp'))


def test_a_backup_is_written_once_and_holds_the_original(tmp_path: Path) -> None:
    cache = _make_cache(tmp_path)
    key = bytes.fromhex('44' * 16)
    _insert(cache, key, _entry(b'before'), inline=True)
    backups = tmp_path / 'backups'

    cache.open(writable=True)
    slot = cache.find_by_body(b'before')
    assert slot is not None
    first = cache.backup_slot(slot, backups)
    cache.write_body(slot, b'after')
    second = cache.backup_slot(slot, backups)
    cache.close()

    assert first == second
    assert parse_entry(first.read_bytes()).body == b'before'


# The client has to be closed


class _StubClient:
    """Serves fixed bodies in place of Roblox."""

    def __init__(self, bodies: dict[int, bytes]) -> None:
        self._bodies = bodies

    def resolve(self, asset_id: int) -> AssetLocation:
        return AssetLocation(asset_id=asset_id, url=f'stub://{asset_id}', asset_type_id=0)

    def download(self, location: AssetLocation) -> bytes:
        return self._bodies[location.asset_id]


def _rule(target: int, replacement: int) -> ReplacementRule:
    return ReplacementRule('r1', 'prueba', target, replacement)


def _swapper(tmp_path: Path, cache: RobloxCache, bodies: dict[int, bytes]) -> CacheSwapper:
    return CacheSwapper(
        _StubClient(bodies),  # type: ignore[arg-type]
        cache,
        tmp_path / 'backups',
        SwapActivity(),
    )


def test_a_run_is_refused_while_roblox_is_open(tmp_path: Path, monkeypatch) -> None:
    from fleasen.cache import swapper as swapper_module

    cache = _make_cache(tmp_path)
    key = bytes.fromhex('55' * 16)
    _insert(cache, key, _entry(b'original bytes'), inline=True)
    monkeypatch.setattr(swapper_module, 'is_roblox_running', lambda: True)

    swapper = _swapper(tmp_path, cache, {1: b'original bytes', 2: b'new bytes'})
    result = swapper.apply([_rule(1, 2)])

    assert result.applied == 0
    assert result.failed == 1
    assert 'Roblox is open' in result.outcomes[0].detail
    # The entry was left exactly as it was.
    cache.open()
    assert cache.find_by_body(b'original bytes') is not None
    cache.close()


def test_a_run_writes_once_the_client_is_closed(tmp_path: Path, monkeypatch) -> None:
    from fleasen.cache import swapper as swapper_module

    cache = _make_cache(tmp_path)
    key = bytes.fromhex('66' * 16)
    _insert(cache, key, _entry(b'original bytes'), inline=True)
    monkeypatch.setattr(swapper_module, 'is_roblox_running', lambda: False)

    swapper = _swapper(tmp_path, cache, {1: b'original bytes', 2: b'new bytes'})
    result = swapper.apply([_rule(1, 2)])
    cache.close()

    assert result.applied == 1
    assert result.failed == 0
    cache.open()
    assert cache.find_by_body(b'new bytes') is not None
    cache.close()


def test_a_write_that_does_not_stick_is_reported_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fleasen.cache import swapper as swapper_module

    cache = _make_cache(tmp_path)
    key = bytes.fromhex('77' * 16)
    _insert(cache, key, _entry(b'original bytes'), inline=True)
    monkeypatch.setattr(swapper_module, 'is_roblox_running', lambda: False)

    original_write = cache.write_body

    def undo_after_write(slot: CacheSlot, body: bytes) -> int:
        written = original_write(slot, body)
        # Roblox puts its own copy back, as a running client does.
        original_write(slot, b'original bytes')
        return written

    monkeypatch.setattr(cache, 'write_body', undo_after_write)

    swapper = _swapper(tmp_path, cache, {1: b'original bytes', 2: b'new bytes'})
    result = swapper.apply([_rule(1, 2)])
    cache.close()

    assert result.applied == 0
    assert result.failed == 1
    assert 'did not keep the new bytes' in result.outcomes[0].detail


# Keeping a written entry


def test_a_written_entry_becomes_a_read_only_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fleasen.cache import swapper as swapper_module

    cache = _make_cache(tmp_path)
    key = bytes.fromhex('88' * 16)
    _insert(cache, key, _entry(b'original bytes'), inline=True)
    monkeypatch.setattr(swapper_module, 'is_roblox_running', lambda: False)

    swapper = _swapper(tmp_path, cache, {1: b'original bytes', 2: b'new bytes'})
    result = swapper.apply([_rule(1, 2)])
    cache.close()

    assert result.applied == 1
    path = cache.path_for(key)
    assert path.exists()
    assert parse_entry(path.read_bytes()).body == b'new bytes'
    assert not os.access(path, os.W_OK)

    cache.open()
    row = cache.connection.execute('select content from files where id = ?', (key,)).fetchone()
    cache.close()
    assert row[0] is None, 'the row should point at the file now'


def test_an_applied_outcome_carries_the_entry_it_wrote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fleasen.cache import swapper as swapper_module

    cache = _make_cache(tmp_path)
    key = bytes.fromhex('99' * 16)
    _insert(cache, key, _entry(b'original bytes'), inline=True)
    monkeypatch.setattr(swapper_module, 'is_roblox_running', lambda: False)

    result = _swapper(tmp_path, cache, {1: b'original bytes', 2: b'new bytes'}).apply([_rule(1, 2)])
    cache.close()

    outcome = result.outcomes[0]
    assert outcome.entry_key == key
    assert outcome.written_body == b'new bytes'
    assert outcome.original_body == b'original bytes'


def test_a_protected_entry_can_still_be_undone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fleasen.cache import swapper as swapper_module

    cache = _make_cache(tmp_path)
    key = bytes.fromhex('aa' * 16)
    _insert(cache, key, _entry(b'original bytes'), inline=True)
    monkeypatch.setattr(swapper_module, 'is_roblox_running', lambda: False)

    swapper = _swapper(tmp_path, cache, {1: b'original bytes', 2: b'new bytes'})
    swapper.apply([_rule(1, 2)])
    cache.close()

    assert swapper.restore_all() == 1
    cache.close()
    assert parse_entry(cache.path_for(key).read_bytes()).body == b'original bytes'


def test_the_watcher_reports_an_entry_that_was_put_back(tmp_path: Path) -> None:
    from fleasen.cache.watch import EntryWatcher

    cache = _make_cache(tmp_path)
    key = bytes.fromhex('bb' * 16)
    _insert(cache, key, _entry(b'ours'), inline=True)

    watcher = EntryWatcher(lambda: _reopen(cache), poll_seconds=0.01, max_seconds=5)
    watcher.start({key: b'ours'}, {key: b'theirs'})

    # Roblox putting its own copy back.
    cache.open(writable=True)
    slot = cache.find_by_body(b'ours')
    assert slot is not None
    cache.write_body(slot, b'theirs')
    cache.close()

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        entries = watcher.entries
        if entries and entries[0].lost_after is not None:
            break
        time.sleep(0.02)
    watcher.stop()

    entry = watcher.entries[0]
    assert entry.lost_after is not None
    assert entry.restored_to_original


def test_the_watcher_leaves_an_untouched_entry_alone(tmp_path: Path) -> None:
    from fleasen.cache.watch import EntryWatcher

    cache = _make_cache(tmp_path)
    key = bytes.fromhex('cc' * 16)
    _insert(cache, key, _entry(b'ours'), inline=True)

    watcher = EntryWatcher(lambda: _reopen(cache), poll_seconds=0.01, max_seconds=5)
    watcher.start({key: b'ours'}, {key: b'theirs'})
    time.sleep(0.15)
    watcher.stop()

    assert watcher.entries[0].lost_after is None
