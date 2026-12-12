"""Thread-local iLink keep-alive connections; no automatic replay of POSTs."""
from __future__ import annotations

import base64
import socket
import ssl
import time
from http.client import HTTPSConnection
from itertools import zip_longest
from threading import local
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit
from urllib.request import getproxies, proxy_bypass


class TransportFailure(OSError):
    """Only locally generated labels may reach the task record."""

    def __init__(self, phase, reason, *, status=None):
        self.status = status
        self.reason = f"{phase}_{reason}"
        super().__init__(self.reason)


def _reason(error):
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, socket.gaierror):
        return "dns"
    if isinstance(error, ssl.SSLEOFError):
        return "tls_eof"
    if isinstance(error, ssl.SSLZeroReturnError):
        return "tls_closed"
    if isinstance(error, ssl.SSLError):
        return "tls"
    if isinstance(error, ConnectionError):
        return "disconnect"
    return "transport"


def _upload_chunks(body, deadline):
    # One sendall of a large PDF applies the socket timeout to the entire
    # transfer. Bound both idle writes and the full upload instead.
    view = memoryview(body)
    for start in range(0, len(view), 65536):
        if time.monotonic() >= deadline:
            raise TimeoutError()
        yield view[start:start + 65536]


def _dial_upload(address, timeout, source_address, *, retry):
    """Vary the first CDN peer on retries. HTTPS still verifies the original hostname."""
    host, port = address
    # A whole family can be unreachable. Rotating a flat DNS answer may
    # then dial the same first reachable peer on every durable attempt.
    families = {}
    for family, _, _, _, endpoint in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        families.setdefault(family, set()).add(endpoint[0])
    if not families:
        raise socket.gaierror()
    routes = []
    for addresses in families.values():
        peers = sorted(addresses)
        start = retry % len(peers)
        routes.append(peers[start:] + peers[:start])
    deadline = time.monotonic() + timeout
    for peer in (ip for group in zip_longest(*routes) for ip in group):
        if peer is None:
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError()
        try:
            return socket.create_connection((peer, port), min(remaining, 6), source_address)
        except OSError as exc:
            last = exc
    raise last


class WeixinHTTP:
    def __init__(self):
        self.local = local()

    def request(self, url, method, headers, body, timeout, *, limit, fallback, retry=0):
        target = urlsplit(url)
        proxy = getproxies().get('https') if not proxy_bypass(target.hostname) else None
        parsed_proxy = urlsplit(proxy) if proxy else None
        upload = method == 'POST' and headers.get('Content-Type') == 'application/octet-stream'
        # urllib owns HTTPS-proxy TLS-in-TLS handling. Keep that supported path.
        if parsed_proxy and parsed_proxy.scheme != 'http':
            self.local.timing = {}
            try:
                return fallback(url, method, headers, body, timeout)
            except HTTPError as exc:
                raise TransportFailure("proxy", f"http_{int(exc.code)}", status=exc.code) from None
            except OSError as exc:
                raise TransportFailure("proxy", _reason(exc)) from None
        pool = getattr(self.local, 'pool', None)
        if pool is None:
            pool = self.local.pool = {}
        key = (target.hostname, target.port or 443, proxy)
        connection = None if upload else pool.get(key)
        reused = connection is not None and connection.sock is not None
        if connection is None:
            if not upload and len(pool) >= 8:
                _, old = pool.popitem()
                old.close()
            host, port = (parsed_proxy.hostname, parsed_proxy.port or 80) if parsed_proxy else key[:2]
            connection = HTTPSConnection(host, port, timeout=timeout)
            if not upload:
                pool[key] = connection
            elif not parsed_proxy:
                # Change only the TCP dialer, never Host, SNI, TLS checks or proxy routing.
                connection._create_connection = lambda addr, t, src: _dial_upload(addr, t, src, retry=retry)
            if parsed_proxy:
                tunnel_headers = {}
                if parsed_proxy.username:
                    credentials = unquote(parsed_proxy.username) + ':' + unquote(parsed_proxy.password or '')
                    tunnel_headers['Proxy-Authorization'] = 'Basic ' + base64.b64encode(credentials.encode()).decode()
                connection.set_tunnel(target.hostname, target.port or 443, headers=tunnel_headers)
        connection.timeout = min(timeout, 15) if upload else timeout
        started = time.monotonic()
        phase = "connect"
        try:
            if connection.sock is None:
                connection.connect()
            if connection.sock is not None:
                connection.sock.settimeout(timeout)
            connected = time.monotonic()
            path = target.path or '/'
            if target.query:
                path += '?' + target.query
            phase = "write"
            if upload and len(body) > 65536:
                headers = {**headers, "Content-Length": str(len(body))}
                body = _upload_chunks(body, time.monotonic() + 3 * timeout)
            connection.request(method, path, body=body, headers=headers)
            phase = "response"
            response = connection.getresponse()
            if not 200 <= response.status < 300 or (upload and response.status != 200):
                raise TransportFailure(phase, f"http_{int(response.status)}", status=response.status)
            # The CDN receipt lives entirely in headers. Do not block on an
            # unrelated response body or reuse its socket for another request.
            phase = "body"
            data = b"" if upload else response.read(limit + 1)
            self.local.timing = {'connection_reused': reused,
                'connect_seconds': connected - started, 'http_seconds': time.monotonic() - connected}
            return data, dict(response.headers)
        except Exception as exc:
            if not upload:
                pool.pop(key, None)
                connection.close()
            self.local.timing = {}
            if isinstance(exc, TransportFailure):
                raise
            raise TransportFailure(phase, _reason(exc)) from None
        finally:
            if upload:
                connection.close()


HTTP = WeixinHTTP()
