r"""Read and rewrite Roblox's local asset cache.

Roblox keeps every downloaded asset under ``%LOCALAPPDATA%\\Roblox``: an
index in ``rbx-storage.db`` and the larger entries as files under
``rbx-storage/<first byte>/<key>``. Small entries live in the database's
own ``content`` column instead. Both hold the same
:mod:`~fleasen.cache.entry` framing, and in both the ``size`` column is
the length of the whole entry.

The key is a 16-byte value this module never computes: it is not a hash
of the URL that any obvious function produces, and it does not have to
be. An entry is found by the bytes it already holds, which is a fact on
disk rather than a guess about Roblox's internals.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import sqlite3
import stat
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Self

from .entry import CacheEntry, EntryFormatError, parse_entry

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

__all__ = ['CacheLockedError', 'CacheSlot', 'RobloxCache']

# Entries whose body came straight off the asset CDN carry no headers, so
# the whole entry is the framing plus the body.
_FRAMING_BYTES: Final = 37
_CONTENT_CATEGORY: Final = 10


class CacheLockedError(RuntimeError):
    """Raised when the cache cannot be written because Roblox holds it."""


@dataclass(slots=True, frozen=True)
class CacheSlot:
    """Where one cache entry lives, and what it holds."""

    key: bytes
    entry: CacheEntry
    inline: bool
    path: Path | None
    category: int

    @property
    def key_hex(self) -> str:
        """Return the key as Roblox names it on disk."""
        return self.key.hex()


class RobloxCache:
    """A read/write view of one Roblox cache directory."""

    def __init__(self, db_path: Path, store_dir: Path) -> None:
        self.db_path = db_path
        self.store_dir = store_dir
        self._connection: sqlite3.Connection | None = None

    # Lifecycle

    def exists(self) -> bool:
        """Return True when this machine has a Roblox cache to work with."""
        return self.db_path.exists()

    def open(self, *, writable: bool = False) -> None:
        """Open the index, optionally for writing.

        Raises
        ------
        CacheLocked
            When Roblox is holding the database and the caller asked to
            write. Roblox rewrites entries as it runs, so a swap applied
            underneath it would be lost or half-written.
        """
        if self._connection is not None:
            return
        connection = sqlite3.connect(str(self.db_path), timeout=2.0)
        connection.text_factory = bytes
        if writable:
            try:
                connection.execute('begin immediate')
                connection.execute('rollback')
            except sqlite3.OperationalError as exc:
                connection.close()
                msg = f'Roblox is using its cache ({exc})'
                raise CacheLockedError(msg) from exc
        self._connection = connection

    def close(self) -> None:
        """Close the index."""
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def __enter__(self) -> Self:
        self.open()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @property
    def connection(self) -> sqlite3.Connection:
        """Return the open connection, opening one if needed."""
        if self._connection is None:
            self.open()
        if self._connection is None:  # pragma: no cover - open() always sets it
            msg = 'the cache index could not be opened'
            raise CacheLockedError(msg)
        return self._connection

    # Reading

    def entry_count(self) -> int:
        """Return how many entries the index holds."""
        row = self.connection.execute('select count(*) from files').fetchone()
        return int(row[0]) if row else 0

    def path_for(self, key: bytes) -> Path:
        """Return where a file-resident entry for *key* lives."""
        name = key.hex()
        return self.store_dir / name[:2] / name

    def read_slot(self, key: bytes, *, size: int, category: int) -> CacheSlot | None:
        """Return the entry stored under *key*, or None when unreadable."""
        row = self.connection.execute('select content from files where id = ?', (key,)).fetchone()
        inline = bool(row and row[0] is not None)
        if inline:
            raw = bytes(row[0])
            path = None
        else:
            path = self.path_for(key)
            try:
                raw = path.read_bytes()
            except OSError:
                return None
        try:
            entry = parse_entry(raw)
        except EntryFormatError:
            return None
        del size
        return CacheSlot(key=key, entry=entry, inline=inline, path=path, category=category)

    def slots_of_size(self, total_size: int) -> Iterator[CacheSlot]:
        """Yield every entry whose stored length is exactly *total_size*."""
        rows = self.connection.execute(
            'select id, size, category from files where size = ?', (total_size,)
        ).fetchall()
        for key, size, category in rows:
            slot = self.read_slot(bytes(key), size=int(size), category=int(category))
            if slot is not None:
                yield slot

    def find_by_body(self, body: bytes) -> CacheSlot | None:
        """Return the entry whose body is exactly *body*.

        The search is narrowed by length first - an asset the size of this
        body leaves at most a handful of candidates - and only those are
        read and compared.
        """
        for extra_headers in (0,):
            total = _FRAMING_BYTES + extra_headers + len(body)
            for slot in self.slots_of_size(total):
                if slot.entry.body == body:
                    return slot
        return None

    def iter_content_slots(self, limit: int | None = None) -> Iterator[CacheSlot]:
        """Yield cached asset bodies, newest first."""
        query = 'select id, size, category from files where category = ? order by atime desc'
        rows = self.connection.execute(query, (_CONTENT_CATEGORY,)).fetchall()
        produced = 0
        for key, size, category in rows:
            if limit is not None and produced >= limit:
                return
            slot = self.read_slot(bytes(key), size=int(size), category=int(category))
            if slot is None:
                continue
            produced += 1
            yield slot

    # Writing

    def backup_slot(self, slot: CacheSlot, backup_dir: Path) -> Path:
        """Copy the untouched entry aside once, and return where it went."""
        backup_dir.mkdir(parents=True, exist_ok=True)
        target = backup_dir / f'{slot.key_hex}.rbxh'
        if not target.exists():
            target.write_bytes(slot.entry.to_bytes())
        return target

    def move_to_file(self, slot: CacheSlot) -> CacheSlot:
        """Store an inline entry as a file instead, and return the new slot.

        Roblox keeps its larger entries as files already and reads both
        shapes, so this only moves where the bytes live. A file can be
        made read-only; a row in the database cannot.
        """
        if not slot.inline:
            return slot
        raw = slot.entry.to_bytes()
        path = self.path_for(slot.key)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.set_writable(path)
        path.write_bytes(raw)
        connection = self.connection
        connection.execute(
            'update files set content = NULL, size = ? where id = ?', (len(raw), slot.key)
        )
        connection.commit()
        return CacheSlot(
            key=slot.key, entry=slot.entry, inline=False, path=path, category=slot.category
        )

    @staticmethod
    def set_writable(path: Path) -> None:
        """Clear the read-only flag, so the entry can be rewritten."""
        with contextlib.suppress(OSError):
            if path.exists():
                path.chmod(stat.S_IWRITE | stat.S_IREAD)

    @staticmethod
    def set_read_only(path: Path) -> bool:
        """Mark the entry read-only and report whether Windows took it."""
        try:
            path.chmod(stat.S_IREAD)
        except OSError:
            return False
        return not os.access(path, os.W_OK)

    def write_body(self, slot: CacheSlot, body: bytes) -> int:
        """Replace the body of *slot* and return the new entry size."""
        rewritten = slot.entry.with_body(body)
        raw = rewritten.to_bytes()
        connection = self.connection
        if slot.inline:
            connection.execute(
                'update files set content = ?, size = ? where id = ?',
                (sqlite3.Binary(raw), len(raw), slot.key),
            )
        else:
            path = slot.path or self.path_for(slot.key)
            path.parent.mkdir(parents=True, exist_ok=True)
            self.set_writable(path)
            temporary = path.with_suffix('.fleasen-tmp')
            temporary.write_bytes(raw)
            shutil.move(str(temporary), str(path))
            connection.execute('update files set size = ? where id = ?', (len(raw), slot.key))
        connection.commit()
        return len(raw)
