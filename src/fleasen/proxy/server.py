"""Core asyncio TLS proxy used to rewrite Roblox asset batch requests.

Architecture
------------
Roblox Player is relaunched with proxy environment variables, so it speaks
HTTP CONNECT to ``127.0.0.1``. Hosts FleaSEN cares about are TLS-terminated
with a leaf certificate signed by the local CA that was installed into the
Player's own ``ssl/cacert.pem``; everything else is tunnelled untouched.

Minimal modification is the rule: only the ``/v1/assets/batch`` request body is
rewritten. Every other byte - request or response - is forwarded exactly as it
arrived, including its original content encoding, because Roblox's libcurl
rejects a body whose framing no longer matches its headers.
"""

from __future__ import annotations

import asyncio
import gzip
import logging
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .trace import tracer
from .upstream import (
    AutoConnector,
    BaseUpstreamConnector,
    DirectIpConnector,
    HttpConnectConnector,
    HttpProxyConfig,
    UnavailableConnector,
    UpstreamConnectResult,
    UpstreamEndpoint,
    UpstreamMode,
    normalize_endpoints,
    normalize_upstream_mode,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from pathlib import Path

    from .replacer import AssetReplacer
    from .trace import ConnectionTrace

logger = logging.getLogger(__name__)

__all__ = [
    'ASSET_DELIVERY_HOST',
    'CDN_HOSTS',
    'INTERCEPT_HOSTS',
    'PROXY_TLS_FALLBACK_VERSION',
    'PROXY_TLS_MAX_VERSION',
    'ReplacerProxy',
]

ASSET_DELIVERY_HOST = 'assetdelivery.roblox.com'
CDN_HOSTS: frozenset[str] = frozenset({'fts.rbxcdn.com', 'contentdelivery.roblox.com'})
INTERCEPT_HOSTS: frozenset[str] = frozenset({ASSET_DELIVERY_HOST, *CDN_HOSTS})

UPSTREAM_ENDPOINT_REFRESH_COOLDOWN_SECONDS = 5.0
UPSTREAM_ENDPOINT_REFRESH_RETRY_TIMEOUT = 3.0

# Temporary Windows compatibility cap for the TLS endpoint Roblox talks to
# locally. The upstream client context stays unrestricted; this only isolates
# the local interception handshake from Windows/OpenSSL middlebox failures.
# The local listener negotiates up to TLS 1.3. Roblox builds that require
# 1.3 reset the connection against a 1.2-capped server, which looks exactly
# like a certificate refusal; a client that only speaks 1.2 still negotiates
# 1.2 here, and the proxy steps the cap down on its own if the handshake
# keeps failing.
PROXY_TLS_MAX_VERSION = ssl.TLSVersion.TLSv1_3
PROXY_TLS_FALLBACK_VERSION = ssl.TLSVersion.TLSv1_2

# How many refused local handshakes a host gets before it is tunnelled
# untouched, and how much CONNECT logging each host produces.
_MITM_ABORT_LIMIT = 3
_MITM_LOG_FIRST = 3

# How often the watchdog looks for connections that stopped moving, and how
# long an upstream gets to send response headers before the wait is reported.
# A tunnelled connection stays open on purpose, so it is never "stuck".
_LONG_LIVED_PHASES = frozenset({'tunnel_open'})

# How many requests and responses per host are logged whatever the settings
# say. Without this the log cannot answer the first question of all: which
# endpoint is Roblox actually asking for.
_TRAFFIC_SAMPLE_LIMIT = 12

# How many idle sessions per host are explained in full before the count in
# the health line speaks for itself.
_IDLE_SESSION_LOG_LIMIT = 3

_STALL_SWEEP_SECONDS = 5.0
_HEALTH_REPORT_SECONDS = 30.0
_UPSTREAM_RESPONSE_TIMEOUT = 45.0
_MITM_LOG_EVERY = 25

_ZSTD_MAGIC = b'\x28\xb5\x2f\xfd'
_GZIP_MAGIC = b'\x1f\x8b'

_BATCH_PATH = b'/v1/assets/batch'
_EXPLICIT_TUNNEL_CONNECT_TIMEOUT = 10.0
_EXPLICIT_TUNNEL_MAX_CANDIDATES = 3


@dataclass
class RawHeaders:
    """One parsed HTTP header block plus the exact bytes it arrived as."""

    first_line: bytes
    headers: dict[bytes, bytes]
    raw_header_block: bytes


@dataclass
class RawBody:
    """An HTTP body in both its wire form and its dechunked payload form."""

    wire: bytes
    payload: bytes
    was_chunked: bool


def _decompress_body(body: bytes, headers: dict[bytes, bytes]) -> bytes:
    """Decompress a gzip or zstd body. Used only when the content must be read."""
    encoding = headers.get(b'content-encoding', b'').lower()
    if not body:
        return body
    if encoding == b'gzip' or body[:2] == _GZIP_MAGIC:
        try:
            return gzip.decompress(body)
        except Exception:
            return body
    if encoding == b'zstd' or body[:4] == _ZSTD_MAGIC:
        try:
            import zstandard

            return zstandard.ZstdDecompressor().decompress(body, max_output_size=64 * 1024 * 1024)
        except Exception:
            return body
    return body


def _build_modified_request(req_line: bytes, headers: dict[bytes, bytes], body: bytes) -> bytes:
    """Build a request carrying a rewritten, uncompressed body."""
    lines = [req_line]
    skip = {
        b'transfer-encoding',
        b'content-length',
        b'content-encoding',
        b'proxy-connection',
        b'proxy-authenticate',
        b'proxy-authorization',
    }
    for key, value in headers.items():
        if key not in skip:
            lines.append(key + b': ' + value)
    lines.append(b'content-length: ' + str(len(body)).encode())
    return b'\r\n'.join(lines) + b'\r\n\r\n' + body


def _reassemble_raw_response(
    status_line: bytes, headers: dict[bytes, bytes], body_raw: bytes
) -> bytes:
    """Rebuild a response forwarding the original body bytes.

    Only hop-by-hop headers are stripped; ``content-encoding`` is preserved
    because the body itself is untouched.
    """
    lines = [status_line]
    hop_by_hop = {
        b'proxy-connection',
        b'proxy-authenticate',
        b'proxy-authorization',
        b'transfer-encoding',
    }
    for key, value in headers.items():
        if key not in hop_by_hop:
            lines.append(key + b': ' + value)
    if b'content-length' not in headers:
        lines.append(b'content-length: ' + str(len(body_raw)).encode())
    return b'\r\n'.join(lines) + b'\r\n\r\n' + body_raw


def _reassemble_raw_request(req_line: bytes, headers: dict[bytes, bytes], body_raw: bytes) -> bytes:
    """Rebuild a request after its body was read and dechunked.

    A bodyless request keeps its original shape: ``Content-Length: 0`` is only
    added when the client itself sent body framing.
    """
    lines = [req_line]
    hop_by_hop = {
        b'proxy-connection',
        b'proxy-authenticate',
        b'proxy-authorization',
        b'transfer-encoding',
    }
    had_body_framing = b'content-length' in headers or b'transfer-encoding' in headers
    for key, value in headers.items():
        if key in hop_by_hop or key == b'content-length':
            continue
        lines.append(key + b': ' + value)
    if body_raw or had_body_framing:
        lines.append(b'content-length: ' + str(len(body_raw)).encode())
    return b'\r\n'.join(lines) + b'\r\n\r\n' + body_raw


def _keep_alive(first_line: bytes, headers: dict[bytes, bytes]) -> bool:
    """Return whether the connection may be reused after this message."""
    connection = headers.get(b'connection', b'').lower()
    if b'close' in connection:
        return False
    return not (b'http/1.0' in first_line.lower() and b'keep-alive' not in connection)


def _parse_status_code(status_line: bytes) -> int:
    """Return the numeric status of a response line, or ``0`` when unparsable."""
    try:
        return int(status_line.split(b' ', 2)[1])
    except IndexError, ValueError:
        return 0


def _is_empty_json_array(body: bytes) -> bool:
    """Return whether *body* is an empty JSON array."""
    return body.strip() == b'[]'


def _body_log_snippet(body: bytes, limit: int = 256) -> str:
    """Return a short, single-line preview of a body for the log."""
    if not body:
        return ''
    text = body[:limit].decode('utf-8', errors='replace')
    text = text.replace('\r', '\\r').replace('\n', '\\n')
    if len(body) > limit:
        text += '…'
    return text


def _format_exc(exc: BaseException) -> str:
    """Return ``Type: message`` for an exception."""
    text = str(exc)
    return f'{type(exc).__name__}: {text}' if text else type(exc).__name__


def _make_proxy_error_response(status_code: int, message: str) -> bytes:
    """Build a plain-text error response served by the proxy itself."""
    reason_map = {
        400: 'Bad Request',
        403: 'Forbidden',
        404: 'Not Found',
        502: 'Bad Gateway',
        503: 'Service Unavailable',
        504: 'Gateway Timeout',
    }
    reason = reason_map.get(status_code, 'Proxy Error')
    body = message.encode('utf-8', errors='replace')
    header = (
        f'HTTP/1.1 {status_code} {reason}\r\n'
        'Content-Type: text/plain; charset=utf-8\r\n'
        f'Content-Length: {len(body)}\r\n'
        'Connection: close\r\n'
        '\r\n'
    ).encode('ascii')
    return header + body


def _make_local_response(status_code: int = 204, body: bytes = b'') -> bytes:
    """Build a short JSON response produced locally instead of upstream."""
    reason_map = {200: 'OK', 204: 'No Content', 404: 'Not Found'}
    reason = reason_map.get(status_code, 'OK')
    base = f'HTTP/1.1 {status_code} {reason}\r\n'.encode('ascii')
    if body:
        return (
            base
            + b'Content-Type: application/json\r\n'
            + f'Content-Length: {len(body)}\r\n'.encode('ascii')
            + b'Connection: keep-alive\r\n\r\n'
            + body
        )
    return base + b'Content-Length: 0\r\nConnection: keep-alive\r\n\r\n'


def _describe_tls(writer: asyncio.StreamWriter) -> str:
    """Return the negotiated protocol, cipher and ALPN of a TLS stream."""
    ssl_object = writer.get_extra_info('ssl_object')
    if ssl_object is None:
        return 'no TLS information'
    cipher = ssl_object.cipher()
    alpn = ssl_object.selected_alpn_protocol()
    sni = getattr(ssl_object, 'server_hostname', None)
    parts = [ssl_object.version() or 'unknown version']
    if cipher:
        parts.append(cipher[0])
    parts.append(f'alpn={alpn or "none"}')
    if sni:
        parts.append(f'sni={sni}')
    return ' '.join(parts)


async def _read_headers_raw(reader: asyncio.StreamReader) -> RawHeaders | None:
    """Read one HTTP header block, preserving the exact wire bytes."""
    raw = bytearray()
    while True:
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=15.0)
        except Exception:
            return None
        if not line:
            return None
        raw += line
        if line in (b'\r\n', b'\n'):
            break
        if len(raw) > 1024 * 1024:
            raise ValueError('HTTP header block too large')

    lines = bytes(raw).splitlines()
    if not lines:
        return None

    first_line = lines[0].rstrip(b'\r\n')
    headers: dict[bytes, bytes] = {}
    for line in lines[1:]:
        stripped = line.rstrip(b'\r\n')
        if not stripped or b':' not in stripped:
            continue
        key, _, value = stripped.partition(b':')
        headers[key.strip().lower()] = value.strip()

    return RawHeaders(first_line=first_line, headers=headers, raw_header_block=bytes(raw))


async def _read_body_wire(reader: asyncio.StreamReader, headers: dict[bytes, bytes]) -> RawBody:
    """Read an HTTP body, keeping the wire bytes and the dechunked payload."""
    transfer_encoding = headers.get(b'transfer-encoding', b'').lower()
    content_length = headers.get(b'content-length', b'')

    if b'chunked' in transfer_encoding:
        wire = bytearray()
        payload = bytearray()
        while True:
            try:
                size_line = await reader.readline()
            except Exception:
                break
            if not size_line:
                break
            wire += size_line
            size_text = size_line.strip().split(b';')[0]
            try:
                chunk_size = int(size_text, 16)
            except ValueError:
                break
            if chunk_size == 0:
                while True:
                    trailer_line = await reader.readline()
                    if not trailer_line:
                        break
                    wire += trailer_line
                    if trailer_line in (b'\r\n', b'\n'):
                        break
                break
            try:
                chunk = await reader.readexactly(chunk_size)
            except asyncio.IncompleteReadError as exc:
                wire += exc.partial
                payload += exc.partial
                break
            try:
                crlf = await reader.readexactly(2)
            except asyncio.IncompleteReadError as exc:
                crlf = exc.partial
            wire += chunk + crlf
            payload += chunk
        return RawBody(wire=bytes(wire), payload=bytes(payload), was_chunked=True)

    if content_length:
        try:
            length = int(content_length)
        except ValueError:
            return RawBody(wire=b'', payload=b'', was_chunked=False)
        if length <= 0:
            return RawBody(wire=b'', payload=b'', was_chunked=False)
        try:
            body = await reader.readexactly(length)
        except asyncio.IncompleteReadError as exc:
            body = exc.partial
        return RawBody(wire=body, payload=body, was_chunked=False)

    return RawBody(wire=b'', payload=b'', was_chunked=False)


@dataclass
class _ExplicitTunnelConnectResult:
    reader: asyncio.StreamReader | None
    writer: asyncio.StreamWriter | None
    endpoint: str | None = None
    error: str | None = None


async def _open_explicit_proxy_tunnel(
    host: str,
    port: int,
    *,
    timeout: float = _EXPLICIT_TUNNEL_CONNECT_TIMEOUT,
) -> _ExplicitTunnelConnectResult:
    """Open a plain-TCP upstream socket for a CONNECT tunnel.

    The client performs the TLS handshake itself once it sees the ``200``
    response, so this only resolves and connects. IPv4 candidates are tried
    first because a broken IPv6 route would otherwise consume the whole
    connection budget.
    """
    started = time.monotonic()
    loop = asyncio.get_running_loop()
    try:
        addr_info = await asyncio.wait_for(
            loop.getaddrinfo(host, port, type=socket.SOCK_STREAM), timeout=timeout
        )
    except Exception as exc:
        elapsed_ms = round((time.monotonic() - started) * 1000)
        return _ExplicitTunnelConnectResult(
            reader=None,
            writer=None,
            error=(
                f'phase=dns host={host} port={port} elapsed_ms={elapsed_ms} '
                f'exception={_format_exc(exc)}'
            ),
        )

    candidates: list[tuple[int, str]] = []
    seen: set[tuple[int, str]] = set()
    for family, socktype, _protocol, _canonname, sockaddr in addr_info:
        if family not in (socket.AF_INET, socket.AF_INET6) or socktype != socket.SOCK_STREAM:
            continue
        address = sockaddr[0]
        if not isinstance(address, str):
            continue
        key = (family, address)
        if key not in seen:
            seen.add(key)
            candidates.append(key)
    candidates.sort(key=lambda candidate: candidate[0] != socket.AF_INET)

    if not candidates:
        elapsed_ms = round((time.monotonic() - started) * 1000)
        return _ExplicitTunnelConnectResult(
            reader=None,
            writer=None,
            error=f'phase=dns host={host} port={port} elapsed_ms={elapsed_ms} no_stream_candidates',
        )

    attempt_candidates = candidates[:_EXPLICIT_TUNNEL_MAX_CANDIDATES]
    if attempt_candidates and not any(
        family == socket.AF_INET6 for family, _address in attempt_candidates
    ):
        ipv6_candidate = next(
            (candidate for candidate in candidates if candidate[0] == socket.AF_INET6),
            None,
        )
        if ipv6_candidate is not None:
            # Keep the IPv4 preference without letting a large A-record set
            # consume every bounded attempt before IPv6 is considered at all.
            attempt_candidates[-1] = ipv6_candidate

    failures: list[str] = []
    for candidate_index, (family, address) in enumerate(attempt_candidates):
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            failures.append('phase=connect budget_exhausted')
            break
        attempt_started = time.monotonic()
        candidates_left = len(attempt_candidates) - candidate_index
        attempt_timeout = remaining / candidates_left
        family_name = 'IPv4' if family == socket.AF_INET else 'IPv6'
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(address, port, family=family), timeout=attempt_timeout
            )
        except Exception as exc:
            elapsed_ms = round((time.monotonic() - attempt_started) * 1000)
            failures.append(
                f'phase=connect family={family_name} ip={address} '
                f'elapsed_ms={elapsed_ms} exception={_format_exc(exc)}'
            )
        else:
            return _ExplicitTunnelConnectResult(
                reader=reader,
                writer=writer,
                endpoint=f'{family_name} {address}',
            )

    total_elapsed_ms = round((time.monotonic() - started) * 1000)
    return _ExplicitTunnelConnectResult(
        reader=None,
        writer=None,
        error=(
            f'host={host} port={port} total_elapsed_ms={total_elapsed_ms} '
            f'candidates={len(candidates)} attempts=[{"; ".join(failures)}]'
        ),
    )


class ReplacerProxy:
    """TLS-terminating asyncio proxy that rewrites Roblox asset batches."""

    def __init__(
        self,
        replacer: AssetReplacer,
        host_certs: dict[str, tuple[Path, Path]],
        default_cert: tuple[Path, Path],
        upstream_endpoints: Mapping[str, Sequence[UpstreamEndpoint | str]] | None = None,
        port: int = 58443,
        max_workers: int = 8,
        upstream_mode: str | UpstreamMode = UpstreamMode.AUTO,
        system_http_proxy: HttpProxyConfig | None = None,
        wire_preserving_passthrough: bool = False,
        tunnel_only: bool = False,
        explicit_proxy: bool = True,
        intercept_hosts: Iterable[str] | None = None,
        max_assetdelivery_connections: int = 16,
        max_cdn_connections: int = 32,
        on_upstream_connect_failure: Callable[[str, str], None] | None = None,
        upstream_endpoint_refresher: Callable[[str], Sequence[UpstreamEndpoint | str]]
        | None = None,
        ca_cert_path: Path | None = None,
        ca_key_path: Path | None = None,
        cert_cache_dir: Path | None = None,
    ) -> None:
        self.replacer = replacer
        self.port = port
        self._upstream_endpoints = normalize_endpoints(upstream_endpoints or {})
        self._server: asyncio.Server | None = None
        self._servers: list[asyncio.Server] = []
        self._watchdog: asyncio.Task[None] | None = None
        self._listening_loopbacks: set[str] = set()
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix='fleasen')
        self._sni_diagnostics_seen: set[str] = set()
        self._fallback_diagnostics_seen: set[tuple[str, str]] = set()
        self._wire_preserving_passthrough = bool(wire_preserving_passthrough)
        self._tunnel_only = bool(tunnel_only)
        self._explicit_proxy = bool(explicit_proxy)
        self._intercept_hosts: frozenset[str] = (
            frozenset(intercept_hosts) if intercept_hosts is not None else INTERCEPT_HOSTS
        )
        self._ca_cert_path = ca_cert_path
        self._ca_key_path = ca_key_path
        self._cert_cache_dir = cert_cache_dir
        self._on_upstream_connect_failure = on_upstream_connect_failure
        self._upstream_connect_failure_notified = False
        self._upstream_endpoint_refresher = upstream_endpoint_refresher
        self._last_upstream_endpoint_refresh: dict[str, float] = {}

        asset_limit = max(1, int(max_assetdelivery_connections or 16))
        cdn_limit = max(1, int(max_cdn_connections or 32))
        self._upstream_host_limits = {
            ASSET_DELIVERY_HOST: asyncio.Semaphore(asset_limit),
            'contentdelivery.roblox.com': asyncio.Semaphore(asset_limit),
            'fts.rbxcdn.com': asyncio.Semaphore(cdn_limit),
        }

        self._direct_connector = DirectIpConnector()
        self._system_http_connector: BaseUpstreamConnector | None = (
            HttpConnectConnector(system_http_proxy, method='system_http_connect')
            if system_http_proxy is not None
            else None
        )
        self._upstream_mode = normalize_upstream_mode(upstream_mode)
        self._connector = self._build_connector()

        # MITM health per intercepted host, so a client that refuses the
        # local certificate is visible in the log instead of silent.
        self._mitm_connects: dict[str, int] = {}
        self._mitm_sessions: dict[str, int] = {}
        self._mitm_aborts: dict[str, int] = {}
        self._mitm_bypassed: set[str] = set()
        self._traffic_samples: dict[str, int] = {}
        self._idle_sessions: dict[str, int] = {}
        self._host_connects: dict[str, int] = {}

        self._local_tls_max_version = PROXY_TLS_MAX_VERSION
        self._host_ssl_ctxs: dict[str, ssl.SSLContext] = {}
        for host, (cert_path, key_path) in host_certs.items():
            self._host_ssl_ctxs[host] = self._server_context(cert_path, key_path)

        # Upstream: verify Roblox certificates while forcing HTTP/1.1, because
        # this proxy does not implement HTTP/2.
        self._upstream_ssl_ctx = ssl.create_default_context()
        self._upstream_ssl_ctx.set_alpn_protocols(['http/1.1'])

        default_cert_path, default_key_path = default_cert
        self._server_ssl_ctx = self._server_context(default_cert_path, default_key_path)
        self._server_ssl_ctx.set_servername_callback(self._sni_callback)

    def _note_mitm_abort(self, host: str, reason: str) -> None:
        """Record a refused local handshake and bypass the host if it persists.

        Roblox dropping the local TLS handshake means it will not accept the
        FleaSEN certificate for *host*. Interception of that host is given up
        after a few tries so the game keeps loading its assets instead of
        showing nothing at all.
        """
        from ..utils import log_buffer

        aborts = self._mitm_aborts.get(host, 0) + 1
        self._mitm_aborts[host] = aborts
        tracer.set_health(self.mitm_report())
        log_buffer.log(
            'TLS',
            f'Roblox dropped the local handshake for {host} ({aborts}/{_MITM_ABORT_LIMIT}): '
            f'{reason}',
        )
        if aborts < _MITM_ABORT_LIMIT or host in self._mitm_bypassed:
            return

        if self._local_tls_max_version != PROXY_TLS_FALLBACK_VERSION:
            # Give the other TLS profile a full set of tries before giving up
            # on the host: some builds want 1.3, older ones only accept 1.2.
            self.set_local_tls_max_version(PROXY_TLS_FALLBACK_VERSION)
            self._mitm_aborts[host] = 0
            log_buffer.log(
                'TLS',
                f'Lowering the local TLS ceiling to '
                f'{PROXY_TLS_FALLBACK_VERSION.name} and retrying {host}',
            )
            return
        self._mitm_bypassed.add(host)
        log_buffer.log(
            'TLS',
            f'Giving up interception of {host} for this session and tunnelling it untouched. '
            f'Replacements will not apply. Check that the FleaSEN CA is inside the '
            f'ssl/cacert.pem of the Roblox build that is actually running.',
        )
        if self._on_upstream_connect_failure is not None:
            try:
                self._on_upstream_connect_failure(host, 'client_rejected_local_certificate')
            except Exception as exc:
                log_buffer.log('TLS', f'MITM bypass callback failed: {exc}')

    def _note_idle_session(self, host: str) -> None:
        """Record a session that was accepted and then used for nothing.

        Roblox completing the local handshake means it trusts the FleaSEN
        certificate: a client that does not trust it fails the handshake
        instead. A trusted session that closes without one byte of HTTP is a
        different refusal - the client checked something else about the
        connection after the handshake and gave up on it.
        """
        from ..utils import log_buffer

        idle = self._idle_sessions.get(host, 0) + 1
        self._idle_sessions[host] = idle
        if idle <= _IDLE_SESSION_LOG_LIMIT:
            log_buffer.log(
                'TLS',
                f'{host}: session #{idle} was accepted and closed without a request. '
                f'Roblox trusts the certificate and still refuses to use the connection',
            )
        tracer.set_health(self.mitm_report())

    def mitm_report(self) -> dict[str, dict[str, int | bool]]:
        """Return per-host interception counters, for diagnostics."""
        hosts = (
            set(self._mitm_connects)
            | set(self._mitm_sessions)
            | set(self._mitm_aborts)
            | set(self._idle_sessions)
        )
        return {
            host: {
                'connects': self._mitm_connects.get(host, 0),
                'sessions': self._mitm_sessions.get(host, 0),
                'aborts': self._mitm_aborts.get(host, 0),
                'idle_sessions': self._idle_sessions.get(host, 0),
                'bypassed': host in self._mitm_bypassed or self._tunnel_only,
            }
            for host in sorted(hosts)
        }

    def _server_context(self, cert_path: Path, key_path: Path) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(cert_path), str(key_path))
        context.verify_mode = ssl.CERT_NONE
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.maximum_version = self._local_tls_max_version
        context.set_alpn_protocols(['http/1.1'])
        return context

    def set_local_tls_max_version(self, version: ssl.TLSVersion) -> None:
        """Update the TLS ceiling used by the client-facing contexts.

        Local interception is normally capped at TLS 1.2 for Windows
        compatibility. Startup diagnostics relax that ceiling when a machine
        cannot complete the capped loopback handshake.
        """
        self._local_tls_max_version = version
        self._server_ssl_ctx.maximum_version = version
        for context in self._host_ssl_ctxs.values():
            context.maximum_version = version

    def _log_sni_once(self, key: str, message: str) -> None:
        if key in self._sni_diagnostics_seen:
            return
        self._sni_diagnostics_seen.add(key)
        from ..utils import log_buffer

        log_buffer.log('TLS', message)

    def _notify_upstream_connect_failure_once(self, host: str, error: str) -> None:
        if self._upstream_connect_failure_notified or self._on_upstream_connect_failure is None:
            return
        self._upstream_connect_failure_notified = True
        try:
            self._on_upstream_connect_failure(host, error)
        except Exception as exc:
            logger.debug('Failed to report upstream connection failure: %s', exc)

    def _sni_callback(
        self,
        ssl_obj: ssl.SSLObject | ssl.SSLSocket,
        server_name: str | None,
        initial_ctx: ssl.SSLContext | ssl.SSLSocket,
    ) -> None:
        del initial_ctx
        name = (server_name or '').lower()
        if name in self._host_ssl_ctxs:
            ssl_obj.context = self._host_ssl_ctxs[name]
            self._log_sni_once(f'known:{name}', f'SNI matched {name}')
            return
        if name:
            self._log_sni_once(
                f'unknown:{name}',
                f'SNI {name} is not intercepted; using the default certificate',
            )
        else:
            self._log_sni_once(
                'missing',
                'Client connected without SNI; using the default certificate',
            )

    def _build_connector(self) -> BaseUpstreamConnector:
        if self._upstream_mode == UpstreamMode.DIRECT_IP:
            return self._direct_connector
        if self._upstream_mode == UpstreamMode.SYSTEM_PROXY:
            return self._system_http_connector or UnavailableConnector(
                'system_http_connect',
                'no system HTTP proxy detected',
            )
        return AutoConnector(
            direct=self._direct_connector,
            system_http_proxy=self._system_http_connector,
            manual_http_proxy=None,
            manual_socks5=None,
        )

    # Lifecycle

    async def start(self) -> None:
        """Bind the loopback listeners."""
        self._server = await asyncio.start_server(
            self._handle_client,
            host='127.0.0.1',
            port=self.port,
            ssl=None if self._explicit_proxy else self._server_ssl_ctx,
            backlog=256,
            reuse_address=True,
        )
        # Port 0 is used by the Windows fallback path: capture the
        # kernel-assigned port before opening the IPv6 companion listener.
        self.port = int(self._server.sockets[0].getsockname()[1])
        self._servers = [self._server]
        self._listening_loopbacks = {'127.0.0.1'}
        mode = 'HTTP CONNECT' if self._explicit_proxy else 'TLS'
        logger.info('FleaSEN proxy listening on 127.0.0.1:%d (%s)', self.port, mode)

        try:
            ipv6_server = await asyncio.start_server(
                self._handle_client,
                host='::1',
                port=self.port,
                ssl=None if self._explicit_proxy else self._server_ssl_ctx,
                backlog=256,
                reuse_address=True,
            )
        except OSError as exc:
            from ..utils import log_buffer

            log_buffer.log(
                'Proxy', f'IPv6 loopback listener unavailable on [::1]:{self.port}: {exc}'
            )
        else:
            self._servers.append(ipv6_server)
            self._listening_loopbacks.add('::1')
            logger.info('FleaSEN proxy listening on [::1]:%d (%s)', self.port, mode)

        tracer.reset()
        self._watchdog = asyncio.create_task(self._watch_connections())

    async def _watch_connections(self) -> None:
        """Report connections that stopped moving, and interception health.

        A proxied connection can die without raising: the client opens the
        tunnel and never sends a ClientHello, or the upstream accepts the
        request and never answers. Both leave the log completely silent, which
        is what made the black-texture report impossible to read. This loop
        turns that silence into a line naming the host, the phase and the age.
        """
        from ..utils import log_buffer

        last_health = 0.0
        try:
            while True:
                await asyncio.sleep(_STALL_SWEEP_SECONDS)
                for trace in tracer.stalled():
                    if trace.phase in _LONG_LIVED_PHASES:
                        continue
                    log_buffer.log(
                        'Stall',
                        f'{trace.label} stuck in {trace.phase} for '
                        f'{trace.stuck_for:.0f}s (age {trace.age:.0f}s, '
                        f'requests={trace.requests})',
                    )

                now = time.monotonic()
                report = self.mitm_report()
                tracer.set_health(report)
                if not report or now - last_health < _HEALTH_REPORT_SECONDS:
                    continue
                last_health = now
                phases = tracer.live_phases()
                live = ', '.join(f'{key}={count}' for key, count in sorted(phases.items()))
                for host, values in sorted(report.items()):
                    log_buffer.log(
                        'Health',
                        f'{host}: connects={values["connects"]} '
                        f'sessions={values["sessions"]} aborts={values["aborts"]} '
                        f'idle={values["idle_sessions"]} '
                        f'bypassed={"yes" if values["bypassed"] else "no"}',
                    )
                log_buffer.log('Health', f'Live connections: {live or "none"}')
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_buffer.log('Stall', f'Connection watchdog stopped: {type(exc).__name__}: {exc}')

    async def serve_forever(self) -> None:
        """Serve until every listener is closed."""
        if not self._servers:
            return
        await asyncio.gather(*(server.serve_forever() for server in self._servers))

    async def stop(self) -> None:
        """Close the listeners and the worker pool."""
        watchdog = self._watchdog
        self._watchdog = None
        if watchdog is not None:
            watchdog.cancel()
            try:
                await watchdog
            except asyncio.CancelledError, Exception:
                pass

        servers = list(self._servers)
        if self._server is not None and self._server not in servers:
            servers.append(self._server)
        for server in servers:
            server.close()
        for server in servers:
            try:
                await asyncio.wait_for(server.wait_closed(), timeout=3.0)
            except Exception:
                pass
        self._servers = []
        self._server = None
        self._listening_loopbacks = set()
        self._executor.shutdown(wait=False, cancel_futures=True)

    def loopback_ips_for_hosts(self) -> tuple[str, ...]:
        """Return the loopback addresses the proxy is actually bound to."""
        ordered = [ip for ip in ('127.0.0.1', '::1') if ip in self._listening_loopbacks]
        return tuple(ordered) or ('127.0.0.1',)

    def set_upstream_endpoints(
        self, endpoints: Mapping[str, Sequence[UpstreamEndpoint | str]]
    ) -> None:
        """Replace the resolved upstream routes."""
        self._upstream_endpoints = normalize_endpoints(endpoints)

    def set_intercept_hosts(self, hosts: Iterable[str]) -> None:
        """Replace the host set that CONNECT handling terminates TLS for."""
        self._intercept_hosts = frozenset(hosts)

    # Upstream

    def _endpoints_for_host(
        self, host: str, max_targets: int | None = None
    ) -> list[UpstreamEndpoint]:
        endpoints = self._upstream_endpoints.get(host, []) or [UpstreamEndpoint(host=host)]
        if max_targets is not None:
            endpoints = endpoints[:max_targets]
        return endpoints

    def _uses_direct_path_without_fallback(self) -> bool:
        if self._upstream_mode == UpstreamMode.DIRECT_IP:
            return True
        return self._upstream_mode == UpstreamMode.AUTO and self._system_http_connector is None

    async def _refresh_upstream_endpoints_after_failure(self, host: str) -> list[UpstreamEndpoint]:
        """Ask the lifecycle layer for fresh endpoints, at most once per cooldown."""
        refresher = self._upstream_endpoint_refresher
        if refresher is None:
            return []

        now = time.monotonic()
        last_attempt = self._last_upstream_endpoint_refresh.get(host, 0.0)
        if now - last_attempt < UPSTREAM_ENDPOINT_REFRESH_COOLDOWN_SECONDS:
            return []
        self._last_upstream_endpoint_refresh[host] = now

        from ..utils import log_buffer

        try:
            refreshed_raw = await asyncio.to_thread(refresher, host)
        except Exception as exc:
            log_buffer.log('Proxy', f'Runtime endpoint refresh failed for {host}: {exc}')
            return []

        refreshed = normalize_endpoints({host: refreshed_raw}).get(host, [])
        if not refreshed:
            return []

        previous = self._upstream_endpoints.get(host, [])
        self._upstream_endpoints[host] = refreshed
        old_ips = ', '.join(endpoint.ip or endpoint.host for endpoint in previous)
        new_ips = ', '.join(endpoint.ip or endpoint.host for endpoint in refreshed)
        log_buffer.log(
            'Proxy', f'Refreshed upstream endpoints for {host}: {old_ips or "none"} -> {new_ips}'
        )
        return refreshed

    async def _connect_upstream(
        self, host: str, *, timeout: float = 10.0, max_targets: int | None = None
    ) -> UpstreamConnectResult:
        endpoints = self._endpoints_for_host(host, max_targets=max_targets)
        semaphore = self._upstream_host_limits.get(host)
        if semaphore is None:
            return await self._connect_upstream_with_recovery(host, endpoints, timeout)
        async with semaphore:
            return await self._connect_upstream_with_recovery(host, endpoints, timeout)

    async def _connect_upstream_with_recovery(
        self, host: str, endpoints: Sequence[UpstreamEndpoint], timeout: float
    ) -> UpstreamConnectResult:
        result = await self._connector.connect(host, endpoints, self._upstream_ssl_ctx, timeout)
        if result.writer is not None or not self._uses_direct_path_without_fallback():
            return result

        refreshed = await self._refresh_upstream_endpoints_after_failure(host)
        if not refreshed:
            return result

        retry = await self._direct_connector.connect(
            host,
            refreshed,
            self._upstream_ssl_ctx,
            timeout=min(timeout, UPSTREAM_ENDPOINT_REFRESH_RETRY_TIMEOUT),
        )
        if retry.writer is None:
            if retry.error:
                result.error = (
                    f'{result.error or "direct path failed"} | refreshed direct_ip: {retry.error}'
                )
            return result

        if isinstance(self._connector, AutoConnector):
            self._connector.note_direct_success(host)
        from ..utils import log_buffer

        log_buffer.log(
            'Proxy', f'Upstream recovered for {host} after endpoint refresh via {retry.endpoint}'
        )
        return retry

    async def log_upstream_self_test(self, hosts: set[str] | None = None) -> None:
        """Probe every configured transport and log which one works per host."""
        from ..utils import log_buffer

        hosts_to_test = sorted(hosts or set(self._upstream_endpoints.keys()))
        matrix: list[BaseUpstreamConnector] = [self._direct_connector]
        if self._system_http_connector is not None:
            matrix.append(self._system_http_connector)

        async def probe(host: str) -> None:
            endpoints = self._endpoints_for_host(host, max_targets=3)
            first_ok_method: str | None = None
            direct_failed = False

            for connector in matrix:
                result = await connector.connect(
                    host, endpoints, self._upstream_ssl_ctx, timeout=3.0
                )
                if result.writer is not None:
                    log_buffer.log('ProxyDiag', f'{host} {result.method}: OK via {result.endpoint}')
                    if first_ok_method is None:
                        first_ok_method = result.method
                    try:
                        result.writer.close()
                        await result.writer.wait_closed()
                    except Exception:
                        pass
                else:
                    log_buffer.log(
                        'ProxyDiag',
                        f'{host} {result.method}: FAILED {result.error or "unknown error"}',
                    )
                    if result.method == UpstreamMode.DIRECT_IP.value:
                        direct_failed = True

            if first_ok_method is not None:
                log_buffer.log('ProxyDiag', f'selected upstream mode for {host}: {first_ok_method}')
                if (
                    first_ok_method != UpstreamMode.DIRECT_IP.value
                    and direct_failed
                    and isinstance(self._connector, AutoConnector)
                ):
                    self._connector.prime_host(host, first_ok_method)
            elif len(matrix) == 1:
                log_buffer.log(
                    'ProxyDiag',
                    'No proxy-capable upstream transport is configured. '
                    'A VPN may not route FleaSEN direct-IP sockets.',
                )

        # Several Roblox hostnames resolve to the same edge IP. Probe serially
        # so startup does not look like a connection burst to router flood
        # protection, and close each probe before opening the next one.
        for host in hosts_to_test:
            await probe(host)

    # Connection handling

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        if self._explicit_proxy:
            await self._handle_explicit_proxy_client(reader, writer)
            return

        from ..utils import log_buffer

        try:
            result = await asyncio.wait_for(_read_headers_raw(reader), timeout=15.0)
        except TimeoutError:
            writer.close()
            return
        if result is None:
            writer.close()
            return

        host_header = result.headers.get(b'host', b'').decode('ascii', errors='replace').lower()
        host = host_header.split(':')[0].strip()
        if host not in self._intercept_hosts:
            writer.close()
            return

        try:
            await self._http_session(result, reader, writer, host)
        except ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError:
            pass
        except Exception as exc:
            log_buffer.log('Proxy', f'Session error for {host}: {exc}')
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _handle_explicit_proxy_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        from ..utils import log_buffer

        try:
            connect_headers = await asyncio.wait_for(_read_headers_raw(reader), timeout=15.0)
        except TimeoutError:
            writer.close()
            return
        if connect_headers is None:
            writer.close()
            return

        parts = connect_headers.first_line.split()
        method = parts[0].upper() if parts else b''
        target = parts[1].decode('ascii', errors='replace') if len(parts) >= 2 else ''
        host, _separator, port_text = target.rpartition(':')
        host = host.strip('[]').lower()
        try:
            port = int(port_text)
        except ValueError:
            port = 0

        if method != b'CONNECT' or not host or not 0 < port <= 65535:
            writer.write(b'HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n')
            try:
                await writer.drain()
            finally:
                writer.close()
            return

        trace = tracer.begin(host, port)
        host_connects = self._host_connects.get(host, 0) + 1
        self._host_connects[host] = host_connects
        if host_connects == 1:
            log_buffer.log('Hosts', f'First CONNECT to {host}:{port}')

        if self._tunnel_only:
            trace.step('tunnel', 'tunnel-only mode: nothing is intercepted')
            await self._tunnel_explicit_proxy_connection(reader, writer, host, port, trace)
            return

        if not (port == 443 and host in self._intercept_hosts):
            trace.step('tunnel', 'host is not intercepted')
            await self._tunnel_explicit_proxy_connection(reader, writer, host, port, trace)
            return

        connects = self._mitm_connects.get(host, 0) + 1
        self._mitm_connects[host] = connects
        trace.step('connect', f'CONNECT #{connects}')
        if connects <= _MITM_LOG_FIRST or connects % _MITM_LOG_EVERY == 0:
            log_buffer.log('TLS', f'CONNECT #{connects} from Roblox for {host}')

        if host in self._mitm_bypassed:
            trace.step('tunnel', 'host bypassed after refused handshakes')
            await self._tunnel_explicit_proxy_connection(reader, writer, host, port, trace)
            return

        writer.write(b'HTTP/1.1 200 Connection Established\r\nProxy-Agent: FleaSEN\r\n\r\n')
        await writer.drain()

        trace.step('handshake', 'waiting for the client hello')
        try:
            await writer.start_tls(self._server_ssl_ctx, ssl_handshake_timeout=15.0)
        except (ConnectionResetError, BrokenPipeError) as exc:
            self._note_mitm_abort(host, f'the client closed the connection ({exc or "reset"})')
            trace.finish('client closed the connection during the handshake')
            return
        except OSError as exc:
            self._note_mitm_abort(host, f'socket error {exc!r}')
            trace.finish(f'handshake socket error {exc!r}')
            return
        except asyncio.CancelledError:
            # CancelledError is not an Exception, so it used to leave no trace
            # at all: a connection would simply vanish from the log.
            trace.finish('handshake cancelled')
            log_buffer.log('TLS', f'Local handshake cancelled for {host}')
            raise
        except Exception as exc:
            self._note_mitm_abort(host, f'{type(exc).__name__}: {exc}')
            trace.finish(f'handshake failed: {type(exc).__name__}: {exc}')
            writer.close()
            return

        sessions = self._mitm_sessions.get(host, 0) + 1
        self._mitm_sessions[host] = sessions
        details = _describe_tls(writer)
        trace.step('tls', details)
        if sessions <= _MITM_LOG_FIRST or sessions % _MITM_LOG_EVERY == 0:
            log_buffer.log(
                'TLS', f'MITM session #{sessions} established with Roblox for {host} ({details})'
            )

        trace.step('wait_request', 'handshake done, waiting for the HTTP request')
        try:
            first_tls_request = await asyncio.wait_for(_read_headers_raw(reader), timeout=15.0)
        except TimeoutError:
            trace.finish('no HTTP request within 15s of the handshake')
            self._note_idle_session(host)
            log_buffer.log(
                'Proxy',
                f'{trace.label} completed the TLS handshake but sent no request in 15s; '
                f'Roblox opened the tunnel and left it idle',
            )
            writer.close()
            return
        if first_tls_request is None:
            trace.finish('client closed before sending a request')
            self._note_idle_session(host)
            writer.close()
            return

        try:
            await self._http_session(first_tls_request, reader, writer, host, trace)
        except ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError:
            trace.finish('client disconnected mid-session')
        except asyncio.CancelledError:
            trace.finish('session cancelled')
            raise
        except Exception as exc:
            trace.finish(f'session error: {type(exc).__name__}: {exc}')
            log_buffer.log('Proxy', f'Session error for {host}: {exc}')
        else:
            trace.finish('session finished normally')
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _tunnel_explicit_proxy_connection(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        host: str,
        port: int,
        trace: ConnectionTrace | None = None,
    ) -> None:
        from ..utils import log_buffer

        if trace is not None:
            trace.step('tunnel_connect', f'opening a plain tunnel to {host}:{port}')
        result = await _open_explicit_proxy_tunnel(host, port)
        if result.writer is None or result.reader is None:
            if trace is not None:
                trace.finish(f'tunnel failed: {result.error or "unknown error"}')
            log_buffer.log(
                'Proxy',
                f'Tunnel failed for {host}:{port}: {result.error or "unknown error"}',
            )
            client_writer.write(b'HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n')
            try:
                await client_writer.drain()
            except ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError, OSError:
                pass
            finally:
                client_writer.close()
            return

        upstream_reader = result.reader
        upstream_writer = result.writer
        if trace is not None:
            trace.step('tunnel_open', f'connected to {result.endpoint or host}')
        client_writer.write(b'HTTP/1.1 200 Connection Established\r\nProxy-Agent: FleaSEN\r\n\r\n')
        try:
            await client_writer.drain()
        except ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError, OSError:
            # Roblox can close a CONNECT socket while the response is in
            # flight during a failed launch: a client disconnect, not a crash.
            if trace is not None:
                trace.finish('client closed the tunnel before it opened')
            upstream_writer.close()
            client_writer.close()
            return

        async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                while True:
                    data = await reader.read(64 * 1024)
                    if not data:
                        break
                    writer.write(data)
                    await writer.drain()
            except ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError, OSError:
                pass
            finally:
                try:
                    writer.close()
                except Exception:
                    pass

        try:
            await asyncio.gather(
                pipe(client_reader, upstream_writer),
                pipe(upstream_reader, client_writer),
            )
        finally:
            if trace is not None:
                trace.finish('tunnel closed')
            for tunnel_writer in (upstream_writer, client_writer):
                try:
                    tunnel_writer.close()
                except Exception:
                    pass

    async def _http_session(
        self,
        first_req: RawHeaders,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        trace: ConnectionTrace | None = None,
    ) -> None:
        from ..utils import log_buffer

        def step(phase: str, detail: str = '') -> None:
            if trace is not None:
                trace.step(phase, detail)

        pending_req: RawHeaders | None = first_req
        up_reader: asyncio.StreamReader | None = None
        up_writer: asyncio.StreamWriter | None = None
        upstream_failure_hint_logged = False

        async def ensure_upstream(path_for_log: str) -> asyncio.StreamWriter | None:
            nonlocal up_reader, up_writer, upstream_failure_hint_logged

            if up_reader is not None and up_writer is not None and not up_writer.is_closing():
                return up_writer

            step('upstream_connect', f'opening TLS to {host}')
            connect_result = await self._connect_upstream(host)
            up_reader = connect_result.reader
            up_writer = connect_result.writer

            if up_reader is not None and up_writer is not None:
                step(
                    'upstream_ready',
                    f'{connect_result.method} via {connect_result.endpoint or host}',
                )
                if (
                    connect_result.method != UpstreamMode.DIRECT_IP.value
                    and connect_result.prior_errors
                ):
                    key = (host, connect_result.method)
                    if key not in self._fallback_diagnostics_seen:
                        self._fallback_diagnostics_seen.add(key)
                        log_buffer.log(
                            'Proxy',
                            f'Upstream direct_ip failed for {host}; using '
                            f'{connect_result.method} via {connect_result.endpoint}',
                        )
                return up_writer

            failure_text = connect_result.error or 'no targets attempted'
            step('upstream_failed', failure_text[:200])
            log_buffer.log(
                'Proxy',
                f'Upstream connect failed for {host}{path_for_log[:180]}; tried {failure_text}',
            )
            if not upstream_failure_hint_logged:
                upstream_failure_hint_logged = True
                log_buffer.log(
                    'Proxy',
                    f'FleaSEN cannot open outbound TLS to {host}. Interception may work '
                    'locally while a firewall, antivirus or VPN blocks FleaSEN outbound.',
                )
                self._notify_upstream_connect_failure_once(host, failure_text)

            writer.write(
                _make_proxy_error_response(
                    502, f'FleaSEN could not connect upstream to {host}. See the FleaSEN logs.'
                )
            )
            try:
                await writer.drain()
            except Exception:
                pass
            return None

        try:
            while True:
                if pending_req is not None:
                    req_raw = pending_req
                    pending_req = None
                else:
                    result = await _read_headers_raw(reader)
                    if result is None:
                        break
                    req_raw = result

                req_first, req_headers = req_raw.first_line, req_raw.headers
                step('request_headers', req_first.decode('ascii', errors='replace')[:160])
                # payload is dechunked; wire preserves the original framing.
                req_body = await _read_body_wire(reader, req_headers)
                req_body_raw = req_body.payload

                parts = req_first.split(b' ', 2)
                path = parts[1].decode('ascii', errors='replace') if len(parts) > 1 else '/'
                is_batch = host == ASSET_DELIVERY_HOST and _BATCH_PATH in req_first
                method = parts[0].decode('ascii', errors='replace') if parts else '?'
                if trace is not None:
                    trace.requests += 1
                    trace.step(
                        'request',
                        f'{method} {path[:160]} body={len(req_body_raw)}B'
                        + (' [batch]' if is_batch else ''),
                    )

                sampled = self._traffic_samples.get(host, 0) + 1
                self._traffic_samples[host] = sampled
                sample = sampled <= _TRAFFIC_SAMPLE_LIMIT
                if sample:
                    log_buffer.log(
                        'Traffic',
                        f'{host} <- {method} {path[:200]} body={len(req_body_raw)}B'
                        + (' [batch]' if is_batch else ''),
                    )

                if is_batch:
                    # Decompress to read and rewrite, then send uncompressed:
                    # Roblox's libcurl accepts either form for a request body.
                    req_body_plain = _decompress_body(req_body_raw, req_headers)
                    req_body_modified = self.replacer.process_batch_request(req_body_plain)
                    step(
                        'batch_rewritten',
                        f'in={len(req_body_plain)}B out={len(req_body_modified)}B',
                    )
                    if _is_empty_json_array(req_body_modified) and not _is_empty_json_array(
                        req_body_plain
                    ):
                        # Every asset in this batch was removed: answering
                        # locally keeps Roblox from downloading them anyway.
                        step('batch_emptied', 'every asset in the batch was removed')
                        writer.write(_make_local_response(200, b'[]'))
                        await writer.drain()
                        if not _keep_alive(req_first, req_headers):
                            break
                        continue
                    up_writer_checked = await ensure_upstream(path)
                    if up_writer_checked is None:
                        break
                    up_writer_checked.write(
                        _build_modified_request(req_first, req_headers, req_body_modified)
                    )
                else:
                    up_writer_checked = await ensure_upstream(path)
                    if up_writer_checked is None:
                        break
                    if self._wire_preserving_passthrough:
                        up_writer_checked.write(req_raw.raw_header_block + req_body.wire)
                    else:
                        up_writer_checked.write(
                            _reassemble_raw_request(req_first, req_headers, req_body_raw)
                        )

                try:
                    await up_writer_checked.drain()
                except ConnectionResetError, BrokenPipeError, OSError:
                    break

                if up_reader is None:
                    break
                step('await_response', f'{host}{path[:160]}')
                try:
                    resp_raw = await asyncio.wait_for(
                        _read_headers_raw(up_reader), timeout=_UPSTREAM_RESPONSE_TIMEOUT
                    )
                except TimeoutError:
                    step(
                        'upstream_timeout',
                        f'no response headers in {_UPSTREAM_RESPONSE_TIMEOUT:.0f}s',
                    )
                    log_buffer.log(
                        'Proxy',
                        f'Upstream {host}{path[:160]} sent no response headers in '
                        f'{_UPSTREAM_RESPONSE_TIMEOUT:.0f}s; closing the session',
                    )
                    break
                if resp_raw is None:
                    step('upstream_closed', 'upstream closed without a response')
                    break
                resp_first, resp_headers = resp_raw.first_line, resp_raw.headers
                resp_body = await _read_body_wire(up_reader, resp_headers)
                resp_body_raw = resp_body.payload

                status_code = _parse_status_code(resp_first)
                step('response', f'{status_code} body={len(resp_body_raw)}B')
                declared = resp_headers.get(b'content-length')
                transfer = resp_headers.get(b'transfer-encoding', b'').decode(
                    'ascii', errors='replace'
                )
                if sample:
                    content_type = resp_headers.get(b'content-type', b'').decode(
                        'ascii', errors='replace'
                    )
                    encoding = resp_headers.get(b'content-encoding', b'').decode(
                        'ascii', errors='replace'
                    )
                    log_buffer.log(
                        'Traffic',
                        f'{host} -> {status_code} {path[:120]} '
                        f'type={content_type or "none"} '
                        f'encoding={encoding or "none"} '
                        f'declared={declared.decode("ascii", "replace") if declared else "none"} '
                        f'te={transfer or "none"} forwarded={len(resp_body_raw)}B '
                        f'passthrough={"on" if self._wire_preserving_passthrough else "off"}',
                    )
                if declared is not None and not transfer:
                    try:
                        expected = int(declared)
                    except ValueError:
                        expected = -1
                    if expected >= 0 and expected != len(resp_body_raw):
                        log_buffer.log(
                            'Proxy',
                            f'Body length mismatch from {host}{path[:120]}: '
                            f'content-length={expected} but {len(resp_body_raw)} bytes were '
                            f'read; Roblox will see a truncated asset',
                        )
                if status_code >= 400:
                    content_type = resp_headers.get(b'content-type', b'').decode(
                        'ascii', errors='replace'
                    )
                    snippet = _body_log_snippet(resp_body_raw)
                    log_buffer.log(
                        'Proxy',
                        f'Upstream HTTP {status_code} from {host}{path[:180]} '
                        f'content-type={content_type or "unknown"} '
                        f'body={len(resp_body_raw)} bytes'
                        + (f' snippet={snippet}' if snippet else ''),
                    )

                if self._wire_preserving_passthrough:
                    writer.write(resp_raw.raw_header_block + resp_body.wire)
                else:
                    writer.write(_reassemble_raw_response(resp_first, resp_headers, resp_body_raw))

                try:
                    await writer.drain()
                except ConnectionResetError, BrokenPipeError, OSError:
                    break

                if not _keep_alive(req_first, req_headers) or not _keep_alive(
                    resp_first, resp_headers
                ):
                    step('close', 'keep-alive not requested')
                    break
                step('idle', 'keep-alive, waiting for the next request')
        finally:
            if up_writer is not None:
                try:
                    up_writer.close()
                except Exception:
                    pass
