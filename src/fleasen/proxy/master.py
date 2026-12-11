"""ProxyMaster: owns the lifecycle of the FleaSEN interception proxy.

Interception strategy
---------------------
1. Generate a local CA and a leaf certificate for every intercepted host.
2. Install that CA into every Roblox install's ``ssl/cacert.pem`` so the
   Player's libcurl trusts the intercepted TLS traffic.
3. Listen on a loopback high port as an ordinary HTTP CONNECT proxy and
   relaunch Roblox Player with proxy environment variables pointing at it.

The hosts file is never written and port 443 is never bound, so FleaSEN runs
as the normal user. Roblox Studio is never relaunched, patched or closed.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import platform
import re
import socket
import ssl
import stat
import subprocess
import tempfile
import threading
import time
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from ..utils import (
    LOCAL_APPDATA,
    PROXY_CA_DIR,
    PROXY_PORT,
    ROBLOX_PROCESS,
    ROBLOX_STUDIO_PROCESS,
    delete_cache,
    format_count,
    is_roblox_running,
    log_buffer,
    run_in_thread,
    terminate_roblox,
    wait_for_roblox_exit,
    wait_for_roblox_window,
)
from ..utils.certs import generate_ca, generate_host_cert, generate_multi_host_cert, get_ca_pem
from ..utils.roblox_dirs import (
    is_roblox_studio_resource_dir,
    load_saved_roblox_dirs,
    save_saved_roblox_dirs,
)
from ..utils.windows import (
    get_roblox_player_exe_path,
    get_roblox_studio_exe_path,
    launch_as_standard_user,
)
from .replacer import AssetReplacer
from .server import (
    INTERCEPT_HOSTS,
    PROXY_TLS_MAX_VERSION,
    ReplacerProxy,
)
from .trace import tracer
from .upstream import UpstreamEndpoint
from .windows_proxy import detect_windows_proxy, detected_http_proxy

if TYPE_CHECKING:
    from ..config.manager import ConfigManager
    from .upstream import HttpProxyConfig
    from .windows_proxy import WindowsProxyInfo

logger = logging.getLogger(__name__)

__all__ = ['ProxyMaster', 'check_and_patch_running_roblox_ca', 'describe_roblox_ca_state']

_WINDOWS_PROACTOR_ACCEPT_WINERROR: Final = 10014
_DNS_FALLBACK_SERVERS: Final = ('8.8.8.8', '1.1.1.1', '1.0.0.1')

_PEM_CERT_BLOCK_RE: Final = re.compile(
    r'-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----',
    re.DOTALL,
)
_CACERT_MIN_HEALTHY_CERTS: Final = 2
_CACERT_MIN_HEALTHY_SIZE_BYTES: Final = 4096
_CACERT_LAUNCH_SETTLE_SECONDS: Final = 2.5
_CACERT_LAUNCH_POLL_SECONDS: Final = 10.0
_CACERT_LAUNCH_POLL_INTERVAL_SECONDS: Final = 0.5
_CACERT_RESTART_DEDUP_SECONDS: Final = 8.0

_CA_COMMON_NAME: Final = 'FleaSEN Proxy CA'
_CA_ORGANIZATION: Final = 'FleaSEN'

_ACTIVE_PROXY_CA_DIR: Path = PROXY_CA_DIR


class _RetryProxyWithWindowsSelector(RuntimeError):
    """Raised to restart the proxy worker on a Windows SelectorEventLoop."""


# Upstream resolution


def _is_routable_public_ip(ip: str) -> bool:
    """Return whether *ip* can legitimately be a Roblox CDN address.

    Loopback, RFC1918, link-local, CGNAT, multicast and reserved ranges are
    rejected: a VPN or a crashed proxy can leave those behind in a resolver
    cache, and connecting to one would loop traffic back into FleaSEN.
    """
    import ipaddress

    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return not (
        address.is_loopback
        or address.is_private
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


def _dns_query_udp(
    hostname: str, server: str, port: int = 53, timeout: float = 3.0, qtype: int = 1
) -> list[str]:
    """Query *server* for A or AAAA records over raw UDP, bypassing the OS resolver.

    This sidesteps the Windows DNS client cache and VPN resolvers that may
    still serve stale entries. Returns address strings, or an empty list on
    any failure. Wire format: RFC 1035 section 4.1.
    """
    import struct

    txid = 0x4653  # 'FS' - easy to spot in a capture
    flags = 0x0100  # standard query, recursion desired
    header = struct.pack('!HHHHHH', txid, flags, 1, 0, 0, 0)

    labels = b''
    for part in hostname.encode('ascii').split(b'.'):
        labels += struct.pack('B', len(part)) + part
    labels += b'\x00'
    packet = header + labels + struct.pack('!HH', qtype, 1)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(packet, (server, port))
        response, _address = sock.recvfrom(4096)
    except OSError:
        return []
    finally:
        sock.close()

    if len(response) < 12:
        return []

    r_txid, _r_flags, r_qdcount, r_ancount, _, _ = struct.unpack('!HHHHHH', response[:12])
    if r_txid != txid or r_ancount == 0:
        return []

    position = 12
    for _ in range(r_qdcount):
        while position < len(response):
            length = response[position]
            position += 1
            if length == 0:
                break
            if length & 0xC0 == 0xC0:
                position += 1
                break
            position += length
        position += 4  # QTYPE + QCLASS

    ips: list[str] = []
    for _ in range(r_ancount):
        if position >= len(response):
            break
        if response[position] & 0xC0 == 0xC0:
            position += 2
        else:
            while position < len(response) and response[position] != 0:
                position += response[position] + 1
            position += 1
        if position + 10 > len(response):
            break
        rtype, _rclass, _ttl, rdlength = struct.unpack('!HHIH', response[position : position + 10])
        position += 10
        if rtype == 1 and rdlength == 4:
            ip = '.'.join(str(byte) for byte in response[position : position + 4])
            if _is_routable_public_ip(ip):
                ips.append(ip)
        elif rtype == 28 and rdlength == 16:
            try:
                ip = socket.inet_ntop(socket.AF_INET6, response[position : position + 16])
            except OSError:
                ip = ''
            if ip and _is_routable_public_ip(ip):
                ips.append(ip)
        position += rdlength

    return ips


def _prefer_ipv4_endpoints(endpoints: list[UpstreamEndpoint]) -> list[UpstreamEndpoint]:
    """Return endpoints ordered IPv4 first.

    Some networks expose broken or very slow Roblox IPv6 routes that surface
    as upstream TLS failures.
    """
    return sorted(
        endpoints,
        key=lambda endpoint: (
            0
            if endpoint.family == socket.AF_INET
            else 1
            if endpoint.family == socket.AF_INET6
            else 2,
            endpoint.ip or endpoint.host,
        ),
    )


def _resolve_real_endpoints(
    hosts: set[str],
    *,
    collect_all_public_fallbacks: bool = False,
    public_dns_timeout: float = 3.0,
) -> dict[str, list[UpstreamEndpoint]]:
    """Resolve upstream routes for the intercepted hosts.

    The OS resolver is preferred because it respects VPN and corporate
    configuration. A raw UDP query to a public resolver is only a last resort:
    public DNS can select a CDN edge that is wrong for the user's route.
    """
    real_endpoints: dict[str, list[UpstreamEndpoint]] = {}
    for host in sorted(hosts):
        endpoints: list[UpstreamEndpoint] = []
        seen: set[tuple[int, str]] = set()

        try:
            results = socket.getaddrinfo(host, 443, socket.AF_UNSPEC, socket.SOCK_STREAM)
        except OSError as exc:
            log_buffer.log('Proxy', f'DNS resolve failed for {host} (OS resolver): {exc}')
            results = []

        for family, _socktype, _proto, _canonname, sockaddr in results:
            if family not in (socket.AF_INET, socket.AF_INET6):
                continue
            ip = sockaddr[0]
            if not isinstance(ip, str):
                continue
            key = (family, ip)
            if key not in seen and _is_routable_public_ip(ip):
                seen.add(key)
                endpoints.append(UpstreamEndpoint(host=host, ip=ip, family=family))

        if endpoints:
            endpoints = _prefer_ipv4_endpoints(endpoints)
            real_endpoints[host] = endpoints
            log_buffer.log('Proxy', f'Resolved {host} -> {endpoints[0].ip} (OS resolver)')
            continue

        log_buffer.log(
            'Proxy',
            f'OS resolver returned no routable endpoints for {host}; trying public DNS.',
        )
        fallback_endpoints: list[UpstreamEndpoint] = []
        fallback_servers: list[str] = []
        for dns_server in _DNS_FALLBACK_SERVERS:
            fallback: list[UpstreamEndpoint] = []
            for family, qtype in ((socket.AF_INET, 1), (socket.AF_INET6, 28)):
                for ip in _dns_query_udp(host, dns_server, timeout=public_dns_timeout, qtype=qtype):
                    key = (family, ip)
                    if key in seen:
                        continue
                    seen.add(key)
                    fallback.append(UpstreamEndpoint(host=host, ip=ip, family=family))
            if fallback:
                fallback_endpoints.extend(fallback)
                fallback_servers.append(dns_server)
                if not collect_all_public_fallbacks:
                    break

        if fallback_endpoints:
            real_endpoints[host] = _prefer_ipv4_endpoints(fallback_endpoints)
            note = f' via {", ".join(fallback_servers)}' if len(fallback_servers) > 1 else ''
            log_buffer.log(
                'Proxy',
                f'Public DNS fallback used for {host}{note}. '
                'This may be incompatible with VPN routing.',
            )
        else:
            log_buffer.log(
                'Proxy',
                f'Warning: could not resolve real IPs for {host} by any method. '
                'A VPN or firewall blocking outbound UDP port 53 is the usual cause.',
            )

    return real_endpoints


def _refresh_real_upstream_endpoints(host: str) -> list[UpstreamEndpoint]:
    """Resolve fresh routes after an intercepted host stopped responding."""
    normalized_host = str(host).strip().lower().rstrip('.')
    if not normalized_host:
        return []
    endpoints = _resolve_real_endpoints(
        {normalized_host},
        collect_all_public_fallbacks=True,
        public_dns_timeout=0.75,
    ).get(normalized_host, [])
    if endpoints:
        joined = ', '.join(endpoint.ip for endpoint in endpoints if endpoint.ip)
        log_buffer.log(
            'Proxy', f'Runtime upstream endpoint refresh for {normalized_host}: {joined}'
        )
    return endpoints


def _log_upstream_ip_coverage(
    hosts: set[str], real_endpoints: dict[str, list[UpstreamEndpoint]]
) -> None:
    for host in sorted(hosts):
        ips = [endpoint.ip for endpoint in real_endpoints.get(host) or [] if endpoint.ip]
        if ips:
            log_buffer.log('Proxy', f'Upstream IP coverage: {host} -> {", ".join(ips)}')
        else:
            log_buffer.log('Proxy', f'Upstream IP coverage: {host} -> NO ROUTABLE IPS')


def _log_system_proxy_info(info: WindowsProxyInfo, system_proxy: HttpProxyConfig | None) -> None:
    log_buffer.log(
        'ProxyDiag',
        f'WinINET proxy enabled: {"yes" if info.wininet_enabled else "no"} '
        f'server={info.wininet_proxy_server or "none"}',
    )
    log_buffer.log('ProxyDiag', f'WinHTTP proxy: {info.winhttp_proxy_server or "none"}')
    if info.wininet_auto_config_url:
        log_buffer.log(
            'ProxyDiag',
            f'PAC detected: {info.wininet_auto_config_url} (unsupported for automatic upstream)',
        )
    if system_proxy is not None:
        log_buffer.log(
            'ProxyDiag', f'System HTTP CONNECT candidate: {system_proxy.host}:{system_proxy.port}'
        )


# TLS self-test


def _connect_explicit_proxy_tls_for_self_test(
    host: str,
    ca_cert_path: Path,
    port: int,
    loopback_host: str = '127.0.0.1',
    tls_max_version: ssl.TLSVersion = PROXY_TLS_MAX_VERSION,
) -> None:
    """Open a CONNECT tunnel through the local proxy and complete a handshake."""
    context = ssl.create_default_context(cafile=str(ca_cert_path))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = tls_max_version
    with socket.create_connection((loopback_host, port), timeout=5.0) as raw_sock:
        request = (
            f'CONNECT {host}:443 HTTP/1.1\r\n'
            f'Host: {host}:443\r\n'
            'Proxy-Connection: keep-alive\r\n'
            '\r\n'
        ).encode('ascii')
        raw_sock.sendall(request)
        response = b''
        while b'\r\n\r\n' not in response and len(response) < 4096:
            chunk = raw_sock.recv(4096)
            if not chunk:
                break
            response += chunk
        first_line = response.split(b'\r\n', 1)[0]
        if b' 200 ' not in first_line:
            raise OSError(f'CONNECT self-test failed: {first_line!r}')
        with context.wrap_socket(raw_sock, server_hostname=host):
            pass


def _run_tls_self_test_sync(
    hosts: set[str],
    ca_cert_path: Path,
    port: int,
    loopback_host: str = '127.0.0.1',
    tls_max_version: ssl.TLSVersion = PROXY_TLS_MAX_VERSION,
) -> tuple[bool, list[str]]:
    failures: list[str] = []
    for host in sorted(hosts):
        try:
            _connect_explicit_proxy_tls_for_self_test(
                host, ca_cert_path, port, loopback_host, tls_max_version
            )
        except Exception as exc:
            failures.append(f'{host}: {type(exc).__name__}: {exc}')
    return not failures, failures


async def _tls_self_test_result(
    hosts: set[str],
    ca_cert_path: Path,
    port: int,
    loopback_host: str = '127.0.0.1',
    tls_max_version: ssl.TLSVersion = PROXY_TLS_MAX_VERSION,
) -> tuple[bool, list[str]]:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None,
        _run_tls_self_test_sync,
        set(hosts),
        ca_cert_path,
        port,
        loopback_host,
        tls_max_version,
    )


def _run_raw_tls_loopback_probe_sync(
    host: str,
    ca_cert_path: Path,
    cert_path: Path,
    key_path: Path,
    loopback_host: str = '127.0.0.1',
    tls_max_version: ssl.TLSVersion = PROXY_TLS_MAX_VERSION,
) -> tuple[bool, str]:
    """Test local TLS over a blocking loopback socket, without asyncio."""
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(str(cert_path), str(key_path))
    server_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    server_ctx.maximum_version = tls_max_version
    server_ctx.set_alpn_protocols(['http/1.1'])

    server_result: dict[str, str] = {}

    def capture_sni(_ssl_obj: object, server_name: str | None, _initial_ctx: object) -> None:
        server_result['sni'] = server_name or '<none>'

    server_ctx.set_servername_callback(capture_sni)

    family = socket.AF_INET6 if ':' in loopback_host else socket.AF_INET
    listener = socket.socket(family, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((loopback_host, 0))
    listener.listen(1)
    listener.settimeout(6.0)
    port = int(listener.getsockname()[1])

    def serve_once() -> None:
        try:
            raw_sock, _address = listener.accept()
            server_result['accepted'] = 'yes'
            with raw_sock:
                raw_sock.settimeout(5.0)
                with server_ctx.wrap_socket(raw_sock, server_side=True) as tls_sock:
                    server_result['protocol'] = tls_sock.version() or 'unknown'
                    cipher = tls_sock.cipher()
                    server_result['cipher'] = cipher[0] if cipher else 'unknown'
        except Exception as exc:
            server_result['error'] = f'{type(exc).__name__}: {exc}'

    server_thread = threading.Thread(target=serve_once, name='FleaSENTlsProbe', daemon=True)
    server_thread.start()

    client_error: str | None = None
    client_protocol = 'unknown'
    client_cipher = 'unknown'
    try:
        client_ctx = ssl.create_default_context(cafile=str(ca_cert_path))
        client_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        client_ctx.maximum_version = tls_max_version
        with socket.create_connection((loopback_host, port), timeout=5.0) as raw_sock:
            with client_ctx.wrap_socket(raw_sock, server_hostname=host) as tls_sock:
                client_protocol = tls_sock.version() or 'unknown'
                cipher = tls_sock.cipher()
                client_cipher = cipher[0] if cipher else 'unknown'
    except Exception as exc:
        client_error = f'{type(exc).__name__}: {exc}'
    finally:
        try:
            listener.close()
        except OSError:
            pass

    server_thread.join(timeout=6.0)
    if client_error is not None:
        return (
            False,
            f'client={client_error}; server={server_result.get("error", "none")}; '
            f'accepted={server_result.get("accepted", "no")}; '
            f'sni={server_result.get("sni", "not-seen")}; '
            f'server_thread_alive={"yes" if server_thread.is_alive() else "no"}',
        )
    if server_thread.is_alive():
        return False, 'server thread did not finish after client handshake'
    if 'error' in server_result:
        return False, f'server={server_result["error"]}'
    return True, f'protocol={client_protocol}; cipher={client_cipher}'


async def _run_raw_tls_loopback_probe(
    host: str,
    ca_cert_path: Path,
    cert_path: Path,
    key_path: Path,
    loopback_host: str = '127.0.0.1',
    tls_max_version: ssl.TLSVersion = PROXY_TLS_MAX_VERSION,
) -> tuple[bool, str]:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None,
        _run_raw_tls_loopback_probe_sync,
        host,
        ca_cert_path,
        cert_path,
        key_path,
        loopback_host,
        tls_max_version,
    )


def _run_in_memory_tls_probe_sync(
    host: str,
    ca_cert_path: Path,
    cert_path: Path,
    key_path: Path,
    tls_max_version: ssl.TLSVersion = PROXY_TLS_MAX_VERSION,
) -> tuple[bool, str]:
    """Exercise OpenSSL and the certificates without touching the socket layer."""
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(str(cert_path), str(key_path))
    server_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    server_ctx.maximum_version = tls_max_version
    server_ctx.set_alpn_protocols(['http/1.1'])

    client_ctx = ssl.create_default_context(cafile=str(ca_cert_path))
    client_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    client_ctx.maximum_version = tls_max_version
    client_ctx.set_alpn_protocols(['http/1.1'])

    client_in, client_out = ssl.MemoryBIO(), ssl.MemoryBIO()
    server_in, server_out = ssl.MemoryBIO(), ssl.MemoryBIO()
    client = client_ctx.wrap_bio(client_in, client_out, server_side=False, server_hostname=host)
    server = server_ctx.wrap_bio(server_in, server_out, server_side=True)
    client_done = False
    server_done = False

    try:
        for _ in range(64):
            if not client_done:
                try:
                    client.do_handshake()
                    client_done = True
                except ssl.SSLWantReadError:
                    pass
            client_bytes = client_out.read()
            if client_bytes:
                server_in.write(client_bytes)

            if not server_done:
                try:
                    server.do_handshake()
                    server_done = True
                except ssl.SSLWantReadError:
                    pass
            server_bytes = server_out.read()
            if server_bytes:
                client_in.write(server_bytes)

            if client_done and server_done:
                cipher = client.cipher()
                cipher_name = cipher[0] if cipher else 'unknown'
                return True, f'protocol={client.version() or "unknown"}; cipher={cipher_name}'
    except Exception as exc:
        return False, f'{type(exc).__name__}: {exc}'

    return False, 'handshake did not complete after 64 in-memory exchanges'


async def _run_in_memory_tls_probe(
    host: str,
    ca_cert_path: Path,
    cert_path: Path,
    key_path: Path,
    tls_max_version: ssl.TLSVersion = PROXY_TLS_MAX_VERSION,
) -> tuple[bool, str]:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None,
        _run_in_memory_tls_probe_sync,
        host,
        ca_cert_path,
        cert_path,
        key_path,
        tls_max_version,
    )


def _log_tls_self_test_passed(hosts: set[str]) -> None:
    log_buffer.log(
        'TLS', f'Startup TLS self-test passed for {format_count(hosts, "intercept host")}'
    )


def _log_tls_self_test_failures(failures: list[str]) -> None:
    for failure in failures:
        log_buffer.log('TLS', f'Startup TLS self-test failed: {failure}')


# CA directory


def _directory_is_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        handle, temp_path = tempfile.mkstemp(prefix='.fleasen-write-test-', dir=str(path))
        os.close(handle)
        Path(temp_path).unlink()
    except OSError:
        return False
    return True


def _select_proxy_ca_dir() -> Path:
    """Return the CA directory for this run, falling back when writes are blocked."""
    global _ACTIVE_PROXY_CA_DIR

    if _directory_is_writable(PROXY_CA_DIR):
        _ACTIVE_PROXY_CA_DIR = PROXY_CA_DIR
        return _ACTIVE_PROXY_CA_DIR

    fallback = PROXY_CA_DIR.with_name(f'{PROXY_CA_DIR.name}_user')
    if _directory_is_writable(fallback):
        log_buffer.log(
            'Certificate',
            f'Configured CA directory is not writable ({PROXY_CA_DIR}); using {fallback}',
        )
        _ACTIVE_PROXY_CA_DIR = fallback
        return _ACTIVE_PROXY_CA_DIR

    _ACTIVE_PROXY_CA_DIR = PROXY_CA_DIR
    return _ACTIVE_PROXY_CA_DIR


def _current_proxy_ca_dir() -> Path:
    return _ACTIVE_PROXY_CA_DIR


# Roblox install discovery


def _extract_exe_from_command(command: str) -> Path | None:
    """Return the executable path from a registry shell-open command string."""
    command = command.strip()
    if not command:
        return None
    if command.startswith('"'):
        closing = command.find('"', 1)
        if closing == -1:
            return None
        return Path(command[1:closing])
    return Path(command.split(' ')[0])


def _scan_for_roblox_exe(root: Path, max_depth: int) -> list[Path]:
    """Return directories up to *max_depth* under *root* holding a Roblox executable."""
    results: list[Path] = []

    def has_roblox_exe(path: Path) -> bool:
        try:
            return (
                Path(os.path.join(path, ROBLOX_PROCESS)).is_file()
                or Path(os.path.join(path, ROBLOX_STUDIO_PROCESS)).is_file()
            )
        except OSError, ValueError:
            return False

    try:
        root_is_dir = root.is_dir()
    except OSError, ValueError:
        return results
    if root_is_dir and has_roblox_exe(root):
        results.append(root)

    def recurse(path: Path, depth: int) -> None:
        try:
            for entry in os.scandir(path):
                if not entry.is_dir():
                    continue
                entry_path = Path(entry.path)
                if has_roblox_exe(entry_path):
                    results.append(entry_path)
                if depth < max_depth:
                    recurse(entry_path, depth + 1)
        except OSError, ValueError:
            pass

    if root_is_dir:
        recurse(root, 1)
    return results


def _find_roblox_dirs(*, include_studio: bool = False) -> list[Path]:
    """Locate Roblox resource directories.

    Sources, combined: registry ``PlayerPath``/``StudioPath`` values, the
    Microsoft Store install under ``C:\\XboxGames``, the ``roblox-player``
    protocol handler, ``Program Files (x86)``, ``%LocalAppData%\\Roblox``, the
    running process, and directories saved by a previous run.
    """
    import winreg

    found: list[Path] = []
    seen: set[str] = set()
    sources: dict[str, set[str]] = {}

    def add(path: Path, source: str) -> bool:
        if '\x00' in str(path):
            return False
        if not include_studio and is_roblox_studio_resource_dir(path):
            return False
        key = str(path)
        sources.setdefault(key, set()).add(source)
        if key in seen:
            return False
        found.append(path)
        seen.add(key)
        return True

    def check_player_path_key(key: Any) -> None:
        for value_name, process_name in (
            ('PlayerPath', ROBLOX_PROCESS),
            ('StudioPath', ROBLOX_STUDIO_PROCESS),
        ):
            try:
                value, value_type = winreg.QueryValueEx(key, value_name)
            except OSError:
                continue
            if value_type != winreg.REG_SZ or not value:
                continue
            value = value.replace('\x00', '').strip()
            if not value:
                continue
            candidate = Path(value)
            if candidate.name.lower() == process_name.lower():
                candidate = candidate.parent
            source = f'Registry {value_name}'
            if Path(os.path.join(str(candidate), process_name)).is_file():
                add(candidate, source)
            else:
                for directory in _scan_for_roblox_exe(candidate, 1):
                    add(directory, source)

    started = time.perf_counter()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software') as hkey:
            index = 0
            while True:
                try:
                    name = winreg.EnumKey(hkey, index)
                    index += 1
                except OSError:
                    break
                if '\x00' in name:
                    continue
                try:
                    with winreg.OpenKey(hkey, name) as subkey:
                        check_player_path_key(subkey)
                        sub_index = 0
                        while True:
                            try:
                                sub_name = winreg.EnumKey(subkey, sub_index)
                                sub_index += 1
                            except OSError:
                                break
                            if '\x00' in sub_name:
                                continue
                            try:
                                with winreg.OpenKey(subkey, sub_name) as sub_subkey:
                                    check_player_path_key(sub_subkey)
                            except OSError, ValueError:
                                pass
                except OSError, ValueError:
                    pass
    except OSError, ValueError:
        pass
    log_buffer.log(
        'Certificate', f'  Registry scan: {int((time.perf_counter() - started) * 1000)} ms'
    )

    for directory in _scan_for_roblox_exe(Path(r'C:\XboxGames\Roblox'), 2):
        add(directory, 'XboxGames\\Roblox')

    for protocol, label in (
        (r'SOFTWARE\Classes\roblox-player\shell\open\command', 'Active Roblox protocol'),
        (r'SOFTWARE\Classes\roblox-studio\shell\open\command', 'Active Studio protocol'),
    ):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, protocol) as key:
                command, value_type = winreg.QueryValueEx(key, '')
                if value_type == winreg.REG_SZ and command:
                    exe_path = _extract_exe_from_command(command)
                    if exe_path is not None:
                        for directory in _scan_for_roblox_exe(exe_path.parent, 2):
                            add(directory, label)
        except OSError, ValueError:
            pass

    for directory in _scan_for_roblox_exe(Path(r'C:\Program Files (x86)\Roblox\Versions'), 2):
        add(directory, 'Program Files Roblox\\Versions')

    for directory in _scan_for_roblox_exe(LOCAL_APPDATA / 'Roblox' / 'Versions', 1):
        add(directory, 'AppData Roblox\\Versions')

    for running_exe in (get_roblox_player_exe_path(), get_roblox_studio_exe_path()):
        if running_exe is not None:
            add(running_exe.parent, 'Running Roblox process')

    for cached_dir in load_saved_roblox_dirs():
        add(cached_dir, 'Saved Roblox directory')

    for candidate in found:
        joined = ', '.join(sorted(sources.get(str(candidate), {'unknown'})))
        log_buffer.log('Certificate', f'  Candidate Roblox install: {candidate} ({joined})')

    save_saved_roblox_dirs(found)
    return found


# Roblox cacert.pem patching


def _normalize_newlines(text: str) -> str:
    return text.replace('\r\n', '\n').replace('\r', '\n')


def _normalize_pem_block(pem_block: str) -> str:
    return f'{_normalize_newlines(pem_block).strip()}\n'


def _is_fleasen_ca_cert_block(pem_block: str) -> bool:
    """Return whether *pem_block* is FleaSEN's own self-signed CA certificate."""
    try:
        from cryptography import x509
        from cryptography.utils import CryptographyDeprecationWarning
        from cryptography.x509.oid import NameOID

        with warnings.catch_warnings():
            warnings.filterwarnings(
                'ignore',
                category=CryptographyDeprecationWarning,
                message=r"Parsed a serial number which wasn't positive.*",
            )
            cert = x509.load_pem_x509_certificate(pem_block.encode('utf-8'))
        common_names = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        organizations = cert.subject.get_attributes_for_oid(NameOID.ORGANIZATION_NAME)
        common_name = common_names[0].value if common_names else ''
        organization = organizations[0].value if organizations else ''
    except Exception:
        return False
    return (
        cert.subject == cert.issuer
        and common_name == _CA_COMMON_NAME
        and organization == _CA_ORGANIZATION
    )


def _analyze_and_strip_fleasen_cas(pem_bundle: str, current_ca_pem: str) -> tuple[str, int, int]:
    """Remove FleaSEN CA blocks; return ``(cleaned, total_found, current_found)``."""
    normalized_bundle = _normalize_newlines(pem_bundle)
    normalized_current = _normalize_pem_block(current_ca_pem)

    parts: list[str] = []
    last_end = 0
    total_found = 0
    current_found = 0

    for match in _PEM_CERT_BLOCK_RE.finditer(normalized_bundle):
        parts.append(normalized_bundle[last_end : match.start()])
        block = match.group(0)
        if _is_fleasen_ca_cert_block(block):
            total_found += 1
            if _normalize_pem_block(block) == normalized_current:
                current_found += 1
        else:
            parts.append(block)
        last_end = match.end()

    parts.append(normalized_bundle[last_end:])
    return ''.join(parts), total_found, current_found


def _describe_cacert_state(ca_file: Path, ca_pem: str) -> dict[str, Any]:
    """Return a diagnostic snapshot of a Roblox ``cacert.pem`` bundle."""
    state: dict[str, Any] = {
        'path': str(ca_file),
        'install': ca_file.parent.parent.name
        if ca_file.parent.name == 'ssl'
        else ca_file.parent.name,
        'exists': False,
        'size': 0,
        'mtime_ns': 0,
        'sha256': '',
        'total_certs': 0,
        'fleasen_certs': 0,
        'current_fleasen_certs': 0,
        'healthy': False,
        'health_reason': 'missing_bundle',
        'error': '',
    }

    try:
        file_stat = ca_file.stat()
    except FileNotFoundError:
        return state
    except OSError as exc:
        state['health_reason'] = 'stat_error'
        state['error'] = str(exc)
        return state

    try:
        raw = ca_file.read_bytes()
    except OSError as exc:
        state['health_reason'] = 'read_error'
        state['error'] = str(exc)
        return state

    text = raw.decode('utf-8', errors='replace')
    total_count = len(_PEM_CERT_BLOCK_RE.findall(_normalize_newlines(text)))
    _cleaned, fleasen_count, current_count = _analyze_and_strip_fleasen_cas(text, ca_pem)

    if file_stat.st_size < _CACERT_MIN_HEALTHY_SIZE_BYTES:
        health_reason = 'bundle_too_small'
    elif total_count < _CACERT_MIN_HEALTHY_CERTS:
        health_reason = 'too_few_certificates'
    elif fleasen_count == 0:
        health_reason = 'fleasen_ca_missing'
    elif fleasen_count != 1:
        health_reason = 'fleasen_ca_duplicate_or_stale'
    elif current_count != 1:
        health_reason = 'fleasen_ca_not_current'
    else:
        health_reason = 'healthy'

    state.update(
        {
            'exists': True,
            'size': file_stat.st_size,
            'mtime_ns': file_stat.st_mtime_ns,
            'sha256': hashlib.sha256(raw).hexdigest(),
            'total_certs': total_count,
            'fleasen_certs': fleasen_count,
            'current_fleasen_certs': current_count,
            'healthy': health_reason == 'healthy',
            'health_reason': health_reason,
        }
    )
    return state


def _format_cacert_state(state: dict[str, Any]) -> str:
    sha = str(state.get('sha256') or '')
    error = state.get('error') or ''
    return (
        f'path={state.get("path")}, exists={"yes" if state.get("exists") else "no"}, '
        f'size={state.get("size")} bytes, sha256={sha[:12] if sha else "none"}, '
        f'total certs={state.get("total_certs")}, '
        f'FleaSEN certs={state.get("fleasen_certs")}, '
        f'current={state.get("current_fleasen_certs")}, '
        f'healthy={"yes" if state.get("healthy") else "no"}, '
        f'reason={state.get("health_reason") or "unknown"}' + (f', error={error}' if error else '')
    )


def _log_cacert_state(
    ca_file: Path, ca_pem: str, reason: str, *, log_healthy: bool = False
) -> dict[str, Any]:
    state = _describe_cacert_state(ca_file, ca_pem)
    is_problem = (
        not state.get('exists') or bool(state.get('error')) or not bool(state.get('healthy'))
    )
    if log_healthy or is_problem:
        log_buffer.log('Certificate', f'{reason}: {_format_cacert_state(state)}')
    if not state.get('exists'):
        log_buffer.log('Certificate', f'WARNING: certificate bundle missing: {ca_file}')
    elif state.get('error'):
        log_buffer.log(
            'Certificate', f'Failed to inspect cacert.pem at {ca_file}: {state["error"]}'
        )
    return state


def _cacert_needs_seed(state: dict[str, Any]) -> bool:
    """Return whether the base trust bundle is missing or clearly truncated."""
    return (
        not bool(state.get('exists'))
        or int(state.get('size') or 0) < _CACERT_MIN_HEALTHY_SIZE_BYTES
        or int(state.get('total_certs') or 0) < _CACERT_MIN_HEALTHY_CERTS
    )


def _clear_write_barriers(path: Path) -> None:
    try:
        mode = path.stat().st_mode
    except OSError:
        return
    desired_mode = mode | stat.S_IWRITE
    if path.is_dir():
        desired_mode |= stat.S_IXUSR
    if desired_mode == mode:
        return
    try:
        path.chmod(desired_mode)
    except OSError:
        pass


def _prepare_cacert_target_for_write(ca_file: Path) -> None:
    """Make Roblox's ``ssl/cacert.pem`` writable before patching it."""
    ssl_dir = ca_file.parent
    resource_dir = ssl_dir.parent
    if resource_dir.exists():
        _clear_write_barriers(resource_dir)
    if ssl_dir.exists():
        _clear_write_barriers(ssl_dir)
    else:
        try:
            ssl_dir.mkdir(exist_ok=True)
        except OSError:
            return
        _clear_write_barriers(ssl_dir)
    if ca_file.exists():
        _clear_write_barriers(ca_file)


def _cacert_is_read_only(ca_file: Path) -> bool:
    try:
        return ca_file.exists() and not bool(ca_file.stat().st_mode & stat.S_IWRITE)
    except OSError:
        return False


def _restore_cacert_read_only(ca_file: Path) -> None:
    try:
        if ca_file.exists():
            ca_file.chmod(ca_file.stat().st_mode & ~stat.S_IWRITE)
    except OSError:
        pass


def _healthy_cacert_source(ca_file: Path, ca_pem: str, dirs: list[Path]) -> Path | None:
    """Find another install whose base trust bundle is intact enough to copy."""
    for candidate_dir in dirs:
        candidate = candidate_dir / 'ssl' / 'cacert.pem'
        if candidate == ca_file:
            continue
        state = _describe_cacert_state(candidate, ca_pem)
        if (
            bool(state.get('exists'))
            and not state.get('error')
            and int(state.get('size') or 0) >= _CACERT_MIN_HEALTHY_SIZE_BYTES
            and int(state.get('total_certs') or 0) >= _CACERT_MIN_HEALTHY_CERTS
        ):
            return candidate
    return None


def _seed_cacert_if_needed(
    ca_file: Path, state: dict[str, Any], install_name: str, ca_pem: str, dirs: list[Path]
) -> bool:
    """Replace a missing or truncated Roblox bundle before inserting the CA."""
    import shutil

    if bool(state.get('error')) or not _cacert_needs_seed(state):
        return False

    source = _healthy_cacert_source(ca_file, ca_pem, dirs)
    if source is not None:
        restore_read_only = _cacert_is_read_only(ca_file)
        try:
            _prepare_cacert_target_for_write(ca_file)
            shutil.copy2(source, ca_file)
        except OSError as exc:
            log_buffer.log(
                'Certificate',
                f'Could not seed cacert.pem from a local bundle for {install_name}: {exc}',
            )
        else:
            log_buffer.log(
                'Certificate',
                f'Seeded cacert.pem from a healthy local bundle for {install_name}: {source}',
            )
            return True
        finally:
            if restore_read_only:
                _restore_cacert_read_only(ca_file)

    restore_read_only = _cacert_is_read_only(ca_file)
    try:
        import certifi

        _prepare_cacert_target_for_write(ca_file)
        shutil.copy2(certifi.where(), ca_file)
    except (OSError, ImportError) as exc:
        log_buffer.log('Certificate', f'Could not seed cacert.pem for {install_name}: {exc}')
        return False
    else:
        log_buffer.log(
            'Certificate', f'Seeded cacert.pem from the Mozilla CA bundle for {install_name}'
        )
        return True
    finally:
        if restore_read_only:
            _restore_cacert_read_only(ca_file)


def _upsert_fleasen_ca_in_cacert(ca_file: Path, ca_pem: str) -> tuple[bool, int, int]:
    """Ensure exactly one current FleaSEN CA exists in *ca_file*.

    Returns
    -------
    tuple
        ``(changed, fleasen_count_before, current_count_before)``.
    """
    restore_read_only = _cacert_is_read_only(ca_file)
    _prepare_cacert_target_for_write(ca_file)
    try:
        existing = ca_file.read_text(encoding='utf-8', errors='replace') if ca_file.exists() else ''
        normalized_existing = _normalize_newlines(existing)
        cleaned, fleasen_count, current_count = _analyze_and_strip_fleasen_cas(existing, ca_pem)
        normalized_current = _normalize_pem_block(ca_pem)

        cleaned = cleaned.rstrip('\n')
        updated = f'{cleaned}\n{normalized_current}' if cleaned else normalized_current

        changed = updated != normalized_existing
        if changed:
            ca_file.write_text(updated, encoding='utf-8')
        return changed, fleasen_count, current_count
    finally:
        if restore_read_only:
            _restore_cacert_read_only(ca_file)


def describe_roblox_ca_state() -> list[dict[str, Any]]:
    """Return the FleaSEN CA state of every Roblox bundle found on disk.

    Used by the diagnostic report: a Roblox install whose ``cacert.pem`` is
    missing the current CA refuses the local certificate, which otherwise only
    shows up as a dropped handshake.
    """
    ca_cert_path = _current_proxy_ca_dir() / 'ca.crt'
    try:
        ca_pem = get_ca_pem(ca_cert_path)
    except OSError as exc:
        return [{'path': str(ca_cert_path), 'error': f'CA not readable: {exc}'}]

    return [
        _describe_cacert_state(roblox_dir / 'ssl' / 'cacert.pem', ca_pem)
        for roblox_dir in _find_roblox_dirs(include_studio=True)
    ]


def _install_ca_into_roblox(ca_pem: str, *, include_studio: bool = False) -> tuple[bool, dict]:
    """Ensure every Roblox ``ssl/cacert.pem`` holds exactly one current FleaSEN CA."""
    started = time.perf_counter()
    dirs = _find_roblox_dirs(include_studio=include_studio)
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    if not dirs:
        log_buffer.log('Certificate', f'No Roblox installs found to patch ({elapsed_ms} ms)')
        return False, {'error': 'no_roblox_installs', 'dirs': []}
    log_buffer.log(
        'Certificate',
        f'Found {format_count(dirs, "Roblox install")} to patch ({elapsed_ms} ms)',
    )

    ok = True
    details: dict[str, list[dict[str, Any]]] = {'patched': [], 'failed': [], 'verified': []}
    for roblox_dir in dirs:
        ca_file = roblox_dir / 'ssl' / 'cacert.pem'
        try:
            _prepare_cacert_target_for_write(ca_file)
            pre_state = _log_cacert_state(
                ca_file, ca_pem, f'cacert.pem health for {roblox_dir.name}'
            )
            seeded = _seed_cacert_if_needed(ca_file, pre_state, roblox_dir.name, ca_pem, dirs)
            changed, fleasen_count, current_count = _upsert_fleasen_ca_in_cacert(ca_file, ca_pem)
            changed = changed or seeded
            post_state = _log_cacert_state(
                ca_file, ca_pem, f'cacert.pem after startup patch for {roblox_dir.name}'
            )
            details['verified'].append(post_state)
            post_healthy = bool(post_state.get('healthy'))
            ok = ok and post_healthy
            already_current = fleasen_count == 1 and current_count == 1 and post_healthy

            if changed and not already_current:
                removed = max(fleasen_count - current_count, 0) + max(current_count - 1, 0)
                if removed:
                    log_buffer.log(
                        'Certificate',
                        f'Refreshed CA in {roblox_dir.name} ({removed} stale entries removed)',
                    )
                else:
                    log_buffer.log('Certificate', f'Installed CA into {roblox_dir.name}')
            elif changed:
                log_buffer.log('Certificate', f'Normalized CA bundle in {roblox_dir.name}')
            else:
                log_buffer.log('Certificate', f'CA already installed in {roblox_dir.name}')

            details['patched'].append(
                {'resource_dir': str(roblox_dir), 'ca_file': str(ca_file), 'changed': changed}
            )
            if not post_healthy:
                details['failed'].append(
                    {
                        'resource_dir': str(roblox_dir),
                        'ca_file': str(ca_file),
                        'error': (
                            'cacert.pem was not launch-healthy after patching '
                            f'(reason={post_state.get("health_reason") or "unknown"})'
                        ),
                    }
                )
        except (PermissionError, OSError, UnicodeDecodeError) as exc:
            log_buffer.log('Certificate', f'Failed to write CA for {roblox_dir.name}: {exc}')
            details['failed'].append(
                {'resource_dir': str(roblox_dir), 'ca_file': str(ca_file), 'error': str(exc)}
            )
            ok = False

    return ok, details


def check_and_patch_running_roblox_ca(exe_path: Path) -> bool:
    """Normalize the CA bundle of a Roblox install that is launching.

    Returns
    -------
    bool
        ``True`` when the bundle needed a repair, so Roblox should be
        relaunched; ``False`` when it was already launch-healthy.
    """
    ca_cert_path = _current_proxy_ca_dir() / 'ca.crt'
    if not ca_cert_path.exists():
        return False

    exe_path = Path(exe_path)
    ca_pem = get_ca_pem(ca_cert_path)
    roblox_dir = exe_path.parent
    ca_file = roblox_dir / 'ssl' / 'cacert.pem'

    try:
        pre_state = _log_cacert_state(
            ca_file, ca_pem, f'cacert.pem before running-instance patch for {roblox_dir.name}'
        )
        seeded = False
        if _cacert_needs_seed(pre_state) and not pre_state.get('error'):
            seed_dirs = _find_roblox_dirs()
            if roblox_dir not in seed_dirs:
                seed_dirs.insert(0, roblox_dir)
            seeded = _seed_cacert_if_needed(ca_file, pre_state, roblox_dir.name, ca_pem, seed_dirs)

        _prepare_cacert_target_for_write(ca_file)
        changed, fleasen_count, current_count = _upsert_fleasen_ca_in_cacert(ca_file, ca_pem)
        changed = changed or seeded
        post_state = _log_cacert_state(
            ca_file, ca_pem, f'cacert.pem after running-instance patch for {roblox_dir.name}'
        )
    except (PermissionError, OSError, UnicodeDecodeError) as exc:
        log_buffer.log('Certificate', f'Failed to inject the CA into the running Roblox: {exc}')
        return False

    was_healthy = bool(pre_state.get('healthy'))
    is_healthy = bool(post_state.get('healthy'))
    if fleasen_count == 1 and current_count == 1 and was_healthy:
        log_buffer.log(
            'Certificate',
            f'Roblox launch detected: cacert.pem already healthy for {roblox_dir.name}',
        )
        return False

    removed = max(fleasen_count - current_count, 0) + max(current_count - 1, 0)
    if current_count == 0:
        log_buffer.log(
            'Certificate',
            f'[ALERT] {exe_path.name} had no valid FleaSEN CA in cacert.pem. '
            'It has been injected; a relaunch may be needed.',
        )
    elif removed:
        log_buffer.log(
            'Certificate',
            f'[ALERT] {exe_path.name} had {removed} stale FleaSEN CA entries; they were removed.',
        )
    elif not was_healthy or not is_healthy:
        log_buffer.log(
            'Certificate',
            f'[ALERT] {exe_path.name} had an incomplete cacert.pem bundle; it was normalized.',
        )

    if changed:
        log_buffer.log('Certificate', f'CA injected into the running Roblox: {roblox_dir.name}')
    return changed or not was_healthy or not is_healthy


# Port diagnostics


def _list_port_listeners(port: int) -> list[dict[str, str | int]]:
    """Return the processes listening on *port*, for bind-failure diagnostics."""
    listeners: list[dict[str, str | int]] = []
    try:
        completed = subprocess.run(
            ['netstat', '-ano', '-p', 'TCP'],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except OSError, subprocess.SubprocessError:
        return listeners

    for line in completed.stdout.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != 'TCP' or parts[3].upper() != 'LISTENING':
            continue
        local_address = parts[1]
        if not local_address.endswith(f':{port}'):
            continue
        try:
            pid = int(parts[4])
        except ValueError:
            continue
        listeners.append({'pid': pid, 'local_address': local_address, 'process_name': 'unknown'})
    return listeners


class ProxyMaster:
    """Owns the FleaSEN proxy worker thread and its startup sequence."""

    def __init__(
        self,
        config_manager: ConfigManager,
        on_proxy_start_error: Callable[[str, dict], None] | None = None,
    ) -> None:
        self.config_manager = config_manager
        self._on_proxy_start_error = on_proxy_start_error
        self.replacer = AssetReplacer(config_manager)

        self._proxy: ReplacerProxy | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._active_proxy_port: int | None = None
        self._env_proxy_loopback_host = '127.0.0.1'
        self._active_local_tls_max_version = PROXY_TLS_MAX_VERSION
        self._tls_startup_attempts: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._env_proxy_ready = threading.Event()
        self._windows_proactor_accept_fault = False
        self._windows_selector_fallback_attempted = False
        self._roblox_player_running = False
        self._cert_refresh_lock = threading.Lock()
        self._last_cert_refresh_by_exe: dict[Path, tuple[float, str]] = {}

    @property
    def is_running(self) -> bool:
        """Return whether the proxy worker is active."""
        return self._running

    def roblox_env_proxy_url(self) -> str:
        """Return the proxy URL passed to Roblox Player through its environment."""
        port = self._active_proxy_port or PROXY_PORT
        host = self._env_proxy_loopback_host
        return f'http://{f"[{host}]" if ":" in host else host}:{port}'

    def set_roblox_player_running(self, running: bool) -> None:
        """Record whether the Player is currently running."""
        self._roblox_player_running = bool(running)

    def wait_for_env_proxy_ready(
        self, timeout: float = 15.0, *, cancelled: Callable[[], bool] | None = None
    ) -> bool:
        """Wait for bind and TLS readiness, allowing the caller to cancel."""
        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline:
            if cancelled is not None and cancelled():
                return False
            if self._env_proxy_ready.wait(min(0.1, max(0.0, deadline - time.monotonic()))):
                return True
            thread = self._thread
            if thread is not None and not thread.is_alive():
                return False
        return self._env_proxy_ready.is_set()

    def _emit_proxy_start_error(self, code: str, details: dict[str, Any]) -> None:
        if self._on_proxy_start_error is None:
            return
        try:
            self._on_proxy_start_error(code, details)
        except Exception as exc:
            log_buffer.log('Proxy', f'Proxy error callback failed: {exc}')

    # Roblox CA helpers

    def _roblox_ca_target(self, exe_path: Path) -> tuple[Path, str] | None:
        ca_cert_path = _current_proxy_ca_dir() / 'ca.crt'
        if not ca_cert_path.exists():
            return None
        return Path(exe_path).parent / 'ssl' / 'cacert.pem', get_ca_pem(ca_cert_path)

    def inspect_env_proxy_roblox_ca(self, exe_path: Path, reason: str) -> dict[str, Any]:
        """Return the CA-bundle state of the install *exe_path* belongs to."""
        target = self._roblox_ca_target(exe_path)
        if target is None:
            return {'healthy': False, 'error': 'Roblox CA target is unavailable'}
        ca_file, ca_pem = target
        return _log_cacert_state(ca_file, ca_pem, reason)

    def ensure_env_proxy_roblox_ca(self, exe_path: Path, *, settle: bool = False) -> dict[str, Any]:
        """Repair and verify the Player's CA bundle before it is relaunched."""
        if settle:
            time.sleep(_CACERT_LAUNCH_SETTLE_SECONDS)
        before = self.inspect_env_proxy_roblox_ca(
            exe_path, f'cacert.pem before launch preparation for {Path(exe_path).name}'
        )
        if not before.get('healthy'):
            check_and_patch_running_roblox_ca(Path(exe_path))
        after = self.inspect_env_proxy_roblox_ca(
            exe_path, f'cacert.pem after launch preparation for {Path(exe_path).name}'
        )
        return {
            'success': bool(after.get('healthy')),
            'healthy': bool(after.get('healthy')),
            'changed': before.get('sha256') != after.get('sha256'),
            'path': after.get('path'),
            'error': after.get('error'),
            'state': after,
        }

    def monitor_env_proxy_roblox_ca(
        self,
        exe_path: Path,
        cancel_event: threading.Event,
        *,
        duration: float = _CACERT_LAUNCH_POLL_SECONDS,
    ) -> dict[str, Any]:
        """Require CA health for the whole post-launch observation window."""
        deadline = time.monotonic() + max(0.0, duration)
        unhealthy_samples = 0
        last_state: dict[str, Any] = {}
        while time.monotonic() < deadline:
            if cancel_event.is_set():
                return {'success': False, 'cancelled': True, 'state': last_state}
            last_state = self.inspect_env_proxy_roblox_ca(
                exe_path, f'post-launch cacert.pem health for {Path(exe_path).name}'
            )
            if last_state.get('healthy'):
                unhealthy_samples = 0
            else:
                unhealthy_samples += 1
                if unhealthy_samples >= 2:
                    return {
                        'success': False,
                        'healthy': False,
                        'path': last_state.get('path'),
                        'error': last_state.get('error') or 'cacert.pem became unhealthy',
                        'state': last_state,
                    }
            cancel_event.wait(_CACERT_LAUNCH_POLL_INTERVAL_SECONDS)
        return {
            'success': bool(last_state.get('healthy')),
            'healthy': bool(last_state.get('healthy')),
            'path': last_state.get('path'),
            'error': last_state.get('error'),
            'state': last_state,
        }

    def refresh_and_restart_roblox(self, exe_path: Path) -> None:
        """Repair the CA bundle of a launching Roblox and restart it once if needed.

        Roblox and third-party bootstrappers can rewrite ``ssl/cacert.pem``
        after the process is first observed, so a single check at launch is
        not enough: the bundle is polled until it settles.
        """
        ca_cert_path = _current_proxy_ca_dir() / 'ca.crt'
        if not ca_cert_path.exists():
            return

        exe_path = Path(exe_path)
        ca_pem = get_ca_pem(ca_cert_path)
        ca_file = exe_path.parent / 'ssl' / 'cacert.pem'

        if not self._cert_refresh_lock.acquire(blocking=False):
            log_buffer.log(
                'Certificate',
                f'CA refresh already running for {exe_path.parent.name}; skipping duplicate',
            )
            return

        try:
            initial_state = _log_cacert_state(
                ca_file, ca_pem, f'launch cacert.pem state for {exe_path.parent.name}'
            )
            now = time.monotonic()
            last_refresh = self._last_cert_refresh_by_exe.get(exe_path)
            initial_sha = str(initial_state.get('sha256') or '')
            if last_refresh is not None:
                last_time, last_sha = last_refresh
                if now - last_time < _CACERT_RESTART_DEDUP_SECONDS and initial_sha == last_sha:
                    log_buffer.log(
                        'Certificate',
                        f'CA repair recently ran for {exe_path.parent.name}; '
                        'skipping a duplicate restart',
                    )
                    return

            time.sleep(_CACERT_LAUNCH_SETTLE_SECONDS)
            last_state = _log_cacert_state(
                ca_file, ca_pem, f'settled cacert.pem state for {exe_path.parent.name}'
            )
            deadline = time.monotonic() + _CACERT_LAUNCH_POLL_SECONDS
            last_sha = str(last_state.get('sha256') or '')
            stable_unhealthy_samples = 0
            while time.monotonic() < deadline:
                if bool(last_state.get('healthy')):
                    log_buffer.log(
                        'Certificate',
                        f'Roblox launch: stable patched certificate for {exe_path.parent.name}',
                    )
                    return
                time.sleep(_CACERT_LAUNCH_POLL_INTERVAL_SECONDS)
                next_state = _log_cacert_state(
                    ca_file, ca_pem, f'polling cacert.pem for {exe_path.parent.name}'
                )
                next_sha = str(next_state.get('sha256') or '')
                if next_sha and next_sha != last_sha:
                    log_buffer.log(
                        'Certificate',
                        f'cacert.pem was overwritten after launch for {exe_path.parent.name}',
                    )
                    stable_unhealthy_samples = 0
                else:
                    stable_unhealthy_samples += 1
                    if stable_unhealthy_samples >= 2:
                        break
                last_state = next_state
                last_sha = next_sha

            self._last_cert_refresh_by_exe[exe_path] = (time.monotonic(), last_sha)
            self._repair_cert_and_restart_roblox(exe_path, ca_pem, ca_file)
        finally:
            self._cert_refresh_lock.release()

    def _repair_cert_and_restart_roblox(self, exe_path: Path, ca_pem: str, ca_file: Path) -> None:
        log_buffer.log('Certificate', 'Roblox has a missing or unstable CA; repairing...')
        check_and_patch_running_roblox_ca(exe_path)
        _log_cacert_state(
            ca_file, ca_pem, f'cacert.pem before Roblox restart for {exe_path.parent.name}'
        )

        if not wait_for_roblox_window(timeout=60.0):
            log_buffer.log(
                'Certificate', 'Roblox window did not appear within 60 s; restarting anyway'
            )
        time.sleep(2)

        log_buffer.log('Certificate', 'Restarting Roblox...')
        terminate_roblox()
        if not wait_for_roblox_exit(timeout=15.0):
            log_buffer.log('Certificate', 'Roblox did not exit within 15 s; skipping the restart')
            return

        try:
            if not launch_as_standard_user(exe_path):
                raise OSError('launch failed')
        except OSError as exc:
            log_buffer.log('Certificate', f'Failed to restart Roblox: {exc}')
        else:
            log_buffer.log('Certificate', f'Roblox restarted: {exe_path.name}')

    # Worker

    @staticmethod
    def _is_windows_proactor_accept_fault(
        loop: asyncio.AbstractEventLoop, context: dict[str, Any]
    ) -> bool:
        exc = context.get('exception')
        return bool(
            'proactor' in type(loop).__name__.lower()
            and context.get('message') == 'Accept failed on a socket'
            and isinstance(exc, OSError)
            and getattr(exc, 'winerror', None) == _WINDOWS_PROACTOR_ACCEPT_WINERROR
        )

    def _install_proxy_loop_diagnostics(self, loop: asyncio.AbstractEventLoop) -> None:
        """Capture accept failures that asyncio's Proactor server loop swallows."""
        self._windows_proactor_accept_fault = False
        runtime = (
            f'Python {platform.python_version()}; OpenSSL={ssl.OPENSSL_VERSION}; '
            f'local_tls_max={PROXY_TLS_MAX_VERSION.name}; OS={platform.platform()}'
        )
        log_buffer.log('ProxyDiag', f'Proxy event loop: {type(loop).__name__}; {runtime}')

        previous_handler = loop.get_exception_handler()

        def handle_loop_exception(
            active_loop: asyncio.AbstractEventLoop, context: dict[str, Any]
        ) -> None:
            if (
                self._is_windows_proactor_accept_fault(active_loop, context)
                and not self._windows_proactor_accept_fault
            ):
                self._windows_proactor_accept_fault = True
                log_buffer.log(
                    'ProxyDiag',
                    'Windows Proactor accept failed after bind: '
                    f'{context.get("exception")!r}. A SelectorEventLoop retry will follow.',
                )
            if previous_handler is not None:
                previous_handler(active_loop, context)
            else:
                active_loop.default_exception_handler(context)

        loop.set_exception_handler(handle_loop_exception)

    def _run_proxy_worker(self) -> None:
        self._windows_selector_fallback_attempted = False
        try:
            try:
                asyncio.run(self._run_proxy())
            except _RetryProxyWithWindowsSelector:
                self._windows_selector_fallback_attempted = True
                log_buffer.log('Proxy', 'Retrying proxy startup with the Windows SelectorEventLoop')
                asyncio.run(self._run_proxy(), loop_factory=asyncio.SelectorEventLoop)
        except Exception as exc:
            log_buffer.log('Error', f'Proxy failed: {exc}')
            self._running = False

    async def _run_startup_tls_self_test(
        self, hosts: set[str], ca_cert_path: Path, port: int
    ) -> bool:
        """Validate local TLS, trying narrow Windows recovery profiles on failure.

        The default is IPv4 plus the TLS 1.2 cap. A failed handshake may be
        caused by that cap or by an IPv4-only loopback filter, so one
        representative host is probed per profile before the full set.
        """
        hosts = set(hosts)
        if not hosts:
            self._tls_startup_attempts = []
            return True

        profiles: list[tuple[str, ssl.TLSVersion]] = [
            ('127.0.0.1', PROXY_TLS_MAX_VERSION),
            ('127.0.0.1', ssl.TLSVersion.MAXIMUM_SUPPORTED),
        ]
        available_loopbacks = (
            set(self._proxy.loopback_ips_for_hosts()) if self._proxy is not None else set()
        )
        if '::1' in available_loopbacks:
            profiles.extend(
                [('::1', PROXY_TLS_MAX_VERSION), ('::1', ssl.TLSVersion.MAXIMUM_SUPPORTED)]
            )

        representative_hosts = {min(hosts)}
        attempts: list[dict[str, Any]] = []
        current_tls_max = PROXY_TLS_MAX_VERSION

        for index, (loopback_host, tls_max_version) in enumerate(profiles):
            if tls_max_version != current_tls_max:
                if self._proxy is None:
                    continue
                self._proxy.set_local_tls_max_version(tls_max_version)
                current_tls_max = tls_max_version

            probe_hosts = representative_hosts if len(profiles) > 1 else hosts
            ok, failures = await _tls_self_test_result(
                probe_hosts, ca_cert_path, port, loopback_host, tls_max_version
            )
            if ok and probe_hosts != hosts:
                ok, failures = await _tls_self_test_result(
                    hosts, ca_cert_path, port, loopback_host, tls_max_version
                )

            attempts.append(
                {
                    'loopback': loopback_host,
                    'tls_max': tls_max_version.name,
                    'ok': ok,
                    'failures': list(failures),
                }
            )
            if ok:
                self._active_local_tls_max_version = tls_max_version
                self._env_proxy_loopback_host = loopback_host
                _log_tls_self_test_passed(hosts)
                if index:
                    url_host = f'[{loopback_host}]' if ':' in loopback_host else loopback_host
                    log_buffer.log(
                        'ProxyDiag',
                        f'Local TLS fallback selected: loopback={url_host}; '
                        f'tls_max={tls_max_version.name}',
                    )
                self._tls_startup_attempts = attempts
                return True

            _log_tls_self_test_failures(failures)

        self._tls_startup_attempts = attempts
        return False

    async def _raise_selector_retry_for_proactor_tls_failure(
        self, *, raw_tls_probe_ok: bool = False
    ) -> None:
        loop = self._loop
        accept_fault = self._windows_proactor_accept_fault
        if (
            loop is None
            or 'proactor' not in type(loop).__name__.lower()
            or (not accept_fault and not raw_tls_probe_ok)
            or self._windows_selector_fallback_attempted
        ):
            return
        log_buffer.log(
            'ProxyDiag',
            'TLS startup self-test failed on the Proactor loop; '
            'cleaning up before the Selector retry',
        )
        if self._proxy is not None:
            try:
                await self._proxy.stop()
            except Exception as exc:
                log_buffer.log('ProxyDiag', f'Failed listener cleanup reported: {exc}')
        self._proxy = None
        self._active_proxy_port = None
        self._env_proxy_ready.clear()
        self._running = False
        raise _RetryProxyWithWindowsSelector

    def start(self) -> None:
        """Start the proxy worker thread."""
        with self._lock:
            if self._running:
                return
            self._env_proxy_ready.clear()
            self._active_proxy_port = None
            self._env_proxy_loopback_host = '127.0.0.1'
            self._active_local_tls_max_version = PROXY_TLS_MAX_VERSION
            self._tls_startup_attempts = []
            self._thread = threading.Thread(
                target=self._run_proxy_worker, daemon=True, name='fleasen-proxy'
            )
            self._thread.start()

    def stop(self) -> None:
        """Stop the proxy and wait for its worker thread to finish."""
        self._env_proxy_ready.clear()
        self.replacer.reset('proxy stop')
        with self._lock:
            if not self._running and not (self._thread and self._thread.is_alive()):
                return
            log_buffer.log('Proxy', 'Stopping proxy...')
            if self._proxy and self._loop and self._loop.is_running():
                try:
                    future = asyncio.run_coroutine_threadsafe(self._proxy.stop(), self._loop)
                    future.result(timeout=3.0)
                except Exception as exc:
                    logger.debug('Proxy stop reported: %s', exc)

        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5.0)
            if self._thread.is_alive():
                log_buffer.log('Proxy', 'Warning: the proxy thread did not stop cleanly')

    async def _run_proxy(self) -> None:
        self._running = True
        self._loop = asyncio.get_running_loop()
        self._install_proxy_loop_diagnostics(self._loop)

        if is_roblox_running():
            log_buffer.log(
                'Cleanup', 'Roblox is already running; skipping the cache clear on launch'
            )
        elif self.config_manager.clear_cache_on_launch:
            log_buffer.log('Cleanup', 'Clear cache on launch is enabled; deleting the cache')

            def delete_and_log() -> None:
                for message in delete_cache():
                    log_buffer.log('Cache', message)

            run_in_thread(delete_and_log)()

        log_buffer.log('Certificate', 'Generating or loading the CA certificate...')
        started = time.perf_counter()
        proxy_ca_dir = _select_proxy_ca_dir()
        try:
            ca_cert_path, ca_key_path = generate_ca(proxy_ca_dir)
        except Exception as exc:
            log_buffer.log('Certificate', f'CA generation failed: {exc}')
            self._running = False
            return

        host_certs: dict[str, tuple[Path, Path]] = {}
        try:
            for host in INTERCEPT_HOSTS:
                host_certs[host] = generate_host_cert(host, ca_cert_path, ca_key_path, proxy_ca_dir)
            default_cert = generate_multi_host_cert(
                'intercept-default', INTERCEPT_HOSTS, ca_cert_path, ca_key_path, proxy_ca_dir
            )
        except Exception as exc:
            log_buffer.log('Certificate', f'Leaf certificate generation failed: {exc}')
            self._running = False
            return

        log_buffer.log(
            'Certificate', f'Certificates ready in {(time.perf_counter() - started) * 1000:.0f} ms'
        )

        ca_pem = get_ca_pem(ca_cert_path)
        ca_patch_ok, ca_patch_details = _install_ca_into_roblox(ca_pem)
        if not ca_patch_ok:
            failed = ca_patch_details.get('failed') or []
            log_buffer.log(
                'Certificate',
                f'{len(failed)} Roblox CA bundles were not launch-healthy at startup; '
                'the actual Player is repaired and verified again before it is relaunched',
            )

        active_hosts = set(INTERCEPT_HOSTS)
        real_endpoints = _resolve_real_endpoints(active_hosts)
        _log_upstream_ip_coverage(active_hosts, real_endpoints)

        windows_proxy_info = detect_windows_proxy()
        system_http_proxy = detected_http_proxy(windows_proxy_info)
        _log_system_proxy_info(windows_proxy_info, system_http_proxy)

        tracer.set_enabled(self.config_manager.debug_logging)
        tunnel_only = self.config_manager.tunnel_only_mode
        if tunnel_only:
            log_buffer.log(
                'ProxyDiag',
                'Tunnel-only mode: every host is forwarded untouched and no replacement '
                'is applied. Use it to tell a FleaSEN problem from a Roblox one.',
            )
        upstream_mode = self.config_manager.upstream_transport_mode
        asset_limit = self.config_manager.max_assetdelivery_connections
        cdn_limit = self.config_manager.max_cdn_connections
        log_buffer.log(
            'ProxyDiag',
            f'Upstream transport: mode={upstream_mode}; '
            f'system_proxy={"yes" if system_http_proxy else "no"}; '
            f'limits assetdelivery={asset_limit} cdn={cdn_limit}',
        )

        listen_port = PROXY_PORT
        self._proxy = ReplacerProxy(
            replacer=self.replacer,
            host_certs=host_certs,
            default_cert=default_cert,
            upstream_endpoints=real_endpoints,
            port=listen_port,
            upstream_mode=upstream_mode,
            system_http_proxy=system_http_proxy,
            wire_preserving_passthrough=self.config_manager.wire_preserving_passthrough,
            tunnel_only=tunnel_only,
            explicit_proxy=True,
            intercept_hosts=active_hosts,
            max_assetdelivery_connections=asset_limit,
            max_cdn_connections=cdn_limit,
            on_upstream_connect_failure=lambda host, error: self._emit_proxy_start_error(
                'upstream_connect_failed', {'host': host, 'error': error}
            ),
            upstream_endpoint_refresher=_refresh_real_upstream_endpoints,
            ca_cert_path=ca_cert_path,
            ca_key_path=ca_key_path,
            cert_cache_dir=proxy_ca_dir,
        )

        await self._proxy.log_upstream_self_test(active_hosts)

        if not await self._start_listener(listen_port):
            return
        listen_port = int(self._proxy.port)
        self._active_proxy_port = listen_port

        if not await self._run_startup_tls_self_test(active_hosts, ca_cert_path, listen_port):
            await self._report_tls_self_test_failure(active_hosts, ca_cert_path, default_cert)
            return

        self._env_proxy_ready.set()
        log_buffer.log('Info', '=' * 50)
        log_buffer.log('Info', 'FleaSEN proxy active')
        log_buffer.log('Info', f'Proxy URL: {self.roblox_env_proxy_url()}')
        log_buffer.log('Info', f'Intercepting: {", ".join(sorted(active_hosts))}')
        log_buffer.log('Info', 'Launch Roblox through FleaSEN, or let FleaSEN relaunch it')
        log_buffer.log('Info', '=' * 50)

        try:
            await self._proxy.serve_forever()
        except asyncio.CancelledError:
            # Stopping the proxy cancels serve_forever: the normal shutdown path.
            pass
        finally:
            self._env_proxy_ready.clear()
            self._running = False

    async def _start_listener(self, listen_port: int) -> bool:
        """Bind the proxy, falling back to a free loopback port when needed."""
        if self._proxy is None:
            return False
        try:
            await self._proxy.start()
        except OSError as exc:
            error_text = str(exc).lower()
            native_error = getattr(exc, 'winerror', None)
            bind_error = (
                exc.errno in (10013, 10048)
                or native_error in (10013, 10048)
                or 'access' in error_text
                or 'address already in use' in error_text
                or 'only one usage of each socket address' in error_text
            )
            owners = _list_port_listeners(listen_port) if bind_error else []
            if bind_error and not owners:
                try:
                    self._proxy.port = 0
                    await self._proxy.start()
                except OSError as fallback_exc:
                    log_buffer.log('Error', f'Failed to bind a fallback proxy port: {fallback_exc}')
                    self._emit_proxy_start_error(
                        'port_bind_failed',
                        {
                            'port': listen_port,
                            'owners': owners,
                            'bind_error': str(exc),
                            'fallback_error': str(fallback_exc),
                        },
                    )
                    self._running = False
                    return False
                log_buffer.log(
                    'Proxy',
                    f'Port {listen_port} was unavailable; using free port {self._proxy.port}',
                )
                return True
            if bind_error:
                owners_summary = '; '.join(
                    f'PID {owner["pid"]} on {owner["local_address"]}' for owner in owners
                )
                log_buffer.log(
                    'Error',
                    f'Cannot bind local proxy port {listen_port}: {owners_summary or exc}',
                )
                self._emit_proxy_start_error(
                    'port_bind_failed',
                    {'port': listen_port, 'owners': owners, 'bind_error': str(exc)},
                )
            else:
                log_buffer.log('Error', f'Failed to start the proxy: {exc}')
            self._running = False
            return False
        except Exception as exc:
            log_buffer.log('Error', f'Failed to start the proxy: {exc}')
            self._running = False
            return False
        return True

    async def _report_tls_self_test_failure(
        self, active_hosts: set[str], ca_cert_path: Path, default_cert: tuple[Path, Path]
    ) -> None:
        """Run the fallback probes, report why TLS failed, and stop the proxy."""
        probe_host = min(active_hosts)
        tls_attempts = list(self._tls_startup_attempts)
        raw_tls_attempts: list[dict[str, Any]] = []
        raw_probe_ok = False

        for attempt in tls_attempts:
            loopback_host = str(attempt.get('loopback') or '127.0.0.1')
            tls_max_name = str(attempt.get('tls_max') or PROXY_TLS_MAX_VERSION.name)
            tls_max_version = getattr(ssl.TLSVersion, tls_max_name, PROXY_TLS_MAX_VERSION)
            candidate_ok, candidate_detail = await _run_raw_tls_loopback_probe(
                probe_host,
                ca_cert_path,
                default_cert[0],
                default_cert[1],
                loopback_host,
                tls_max_version,
            )
            raw_tls_attempts.append(
                {
                    'loopback': loopback_host,
                    'tls_max': tls_max_name,
                    'ok': candidate_ok,
                    'detail': candidate_detail,
                }
            )
            log_buffer.log(
                'TLS',
                f'Raw TLS loopback probe {"passed" if candidate_ok else "failed"} for '
                f'{probe_host}: loopback={loopback_host}; tls_max={tls_max_name}; '
                f'{candidate_detail}',
            )
            if candidate_ok:
                raw_probe_ok = True
                break

        memory_probe_ok = False
        seen_tls_max: set[str] = set()
        for attempt in tls_attempts:
            tls_max_name = str(attempt.get('tls_max') or PROXY_TLS_MAX_VERSION.name)
            if tls_max_name in seen_tls_max:
                continue
            seen_tls_max.add(tls_max_name)
            tls_max_version = getattr(ssl.TLSVersion, tls_max_name, PROXY_TLS_MAX_VERSION)
            candidate_ok, candidate_detail = await _run_in_memory_tls_probe(
                probe_host, ca_cert_path, default_cert[0], default_cert[1], tls_max_version
            )
            log_buffer.log(
                'TLS',
                f'In-memory TLS probe {"passed" if candidate_ok else "failed"} for '
                f'{probe_host}: tls_max={tls_max_name}; {candidate_detail}',
            )
            memory_probe_ok = memory_probe_ok or candidate_ok

        if memory_probe_ok and not raw_probe_ok:
            log_buffer.log(
                'ProxyDiag',
                'OpenSSL and the certificates pass in memory while every local TCP TLS '
                'profile fails: a Windows socket or filter driver is the likely boundary',
            )

        await self._raise_selector_retry_for_proactor_tls_failure(raw_tls_probe_ok=raw_probe_ok)
        log_buffer.log(
            'Error', 'Proxy startup aborted: the TLS self-test failed for the intercept hosts'
        )
        self._emit_proxy_start_error(
            'tls_self_test_failed',
            {
                'hosts': sorted(active_hosts),
                'event_loop': type(self._loop).__name__,
                'python': platform.python_version(),
                'tls_attempts': tls_attempts,
                'raw_tls_attempts': raw_tls_attempts,
                'in_memory_tls_ok': memory_probe_ok,
                'raw_tls_loopback_ok': raw_probe_ok,
            },
        )
        if self._proxy is not None:
            await self._proxy.stop()
        self._running = False
