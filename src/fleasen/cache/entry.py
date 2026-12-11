"""The on-disk format of one Roblox cache entry.

Every field here was read off this machine's own ``rbx-storage``, never
guessed. The layout, for format version 2:

===========  ==========================================================
``[0:4]``    ``RBXH``
``[4:8]``    format version, little-endian uint32
``[8:12]``   length of the URL that follows
``[12:..]``  the URL, then one NUL byte
then         six little-endian uint32: status, header length, unknown,
             body length, a 32-bit value, unknown
then         the headers, then the body
===========  ==========================================================

Two fields are still unknown and are therefore carried over untouched
rather than recomputed: the third uint32 and the sixth. The fifth is a
32-bit value that is *not* CRC-32 or Adler-32 of the body - both were
tested against real entries and neither matched - so a rewritten entry
keeps the value the original carried. If Roblox verifies it, a swap will
be refused in game, and that is the one thing this module cannot settle
on its own.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Final

__all__ = ['ENTRY_MAGIC', 'ENTRY_VERSION', 'CacheEntry', 'EntryFormatError', 'parse_entry']

ENTRY_MAGIC: Final = b'RBXH'
ENTRY_VERSION: Final = 2

_HEADER_STRUCT: Final = struct.Struct('<IIIIII')
_PREFIX_STRUCT: Final = struct.Struct('<4sII')


class EntryFormatError(ValueError):
    """Raised when a blob is not a cache entry this module understands."""


@dataclass(slots=True)
class CacheEntry:
    """One parsed cache entry, with the body separated from its framing."""

    version: int
    url: str
    status: int
    headers: bytes
    body: bytes
    unknown_third: int
    checksum: int
    unknown_sixth: int

    @property
    def total_size(self) -> int:
        """Return the size the serialised entry occupies."""
        return (
            _PREFIX_STRUCT.size
            + len(self.url.encode('utf-8'))
            + 1
            + _HEADER_STRUCT.size
            + len(self.headers)
            + len(self.body)
        )

    def with_body(self, body: bytes) -> CacheEntry:
        """Return a copy of this entry carrying *body* instead."""
        return CacheEntry(
            version=self.version,
            url=self.url,
            status=self.status,
            headers=self.headers,
            body=body,
            unknown_third=self.unknown_third,
            checksum=self.checksum,
            unknown_sixth=self.unknown_sixth,
        )

    def to_bytes(self) -> bytes:
        """Serialise the entry exactly as Roblox stores it."""
        url_bytes = self.url.encode('utf-8')
        return b''.join(
            (
                _PREFIX_STRUCT.pack(ENTRY_MAGIC, self.version, len(url_bytes)),
                url_bytes,
                b'\x00',
                _HEADER_STRUCT.pack(
                    self.status,
                    len(self.headers),
                    self.unknown_third,
                    len(self.body),
                    self.checksum,
                    self.unknown_sixth,
                ),
                self.headers,
                self.body,
            )
        )


def parse_entry(raw: bytes) -> CacheEntry:
    """Parse *raw* into a :class:`CacheEntry`.

    Raises
    ------
    EntryFormatError
        When the blob is truncated, carries another magic, or declares a
        body longer than the bytes that follow it.
    """
    if len(raw) < _PREFIX_STRUCT.size:
        msg = f'entry is {len(raw)} bytes, too short to hold a header'
        raise EntryFormatError(msg)

    magic, version, url_len = _PREFIX_STRUCT.unpack_from(raw, 0)
    if magic != ENTRY_MAGIC:
        msg = f'entry starts with {magic!r}, not {ENTRY_MAGIC!r}'
        raise EntryFormatError(msg)

    url_end = _PREFIX_STRUCT.size + url_len
    fields_at = url_end + 1
    if len(raw) < fields_at + _HEADER_STRUCT.size:
        msg = f'entry declares a {url_len}-byte URL but is only {len(raw)} bytes'
        raise EntryFormatError(msg)

    url = raw[_PREFIX_STRUCT.size : url_end].decode('utf-8', errors='replace')
    status, header_len, third, body_len, checksum, sixth = _HEADER_STRUCT.unpack_from(
        raw, fields_at
    )

    headers_at = fields_at + _HEADER_STRUCT.size
    body_at = headers_at + header_len
    if len(raw) < body_at + body_len:
        msg = (
            f'entry declares {header_len} header bytes and {body_len} body bytes '
            f'but holds {len(raw) - headers_at} after its framing'
        )
        raise EntryFormatError(msg)

    return CacheEntry(
        version=version,
        url=url,
        status=status,
        headers=raw[headers_at:body_at],
        body=raw[body_at : body_at + body_len],
        unknown_third=third,
        checksum=checksum,
        unknown_sixth=sixth,
    )
