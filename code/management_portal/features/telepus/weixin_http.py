"""Thread-local iLink keep-alive connections; no automatic replay of POSTs."""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.client import HTTPException, HTTPSConnection
from itertools import zip_longest
from threading import local
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit
from urllib.request import getproxies, proxy_bypass

from .configuration import setting

_CHUNK_BYTES = 64 * 1024


class TransportFailure(OSError):
    """Only locally generated labels may reach the task record."""

    def __init__(self, phase, reason, *, status=None):
        self.metrics = {}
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


def _write_budget(size, timeout):
    # Allow one second per 64 KiB on large bodies. Keep the idle timeout
    # independent and bound even a continuously progressing transfer.
    if size <= _CHUNK_BYTES:
        return timeout
    return max(3 * timeout, min(10 * timeout, (size + _CHUNK_BYTES - 1) // _CHUNK_BYTES))


def _upload_chunks(body, deadline, metrics):
    view = memoryview(body)
    for start in range(0, len(view), _CHUNK_BYTES):
        if time.monotonic() >= deadline:
            raise TimeoutError()
        chunk = view[start:start + _CHUNK_BYTES]
        yield chunk
        # http.client resumes iteration only after sendall returned. This is
        # a lower bound on local writes, never a remote acknowledgement.
        metrics["completed_bytes"] += len(chunk)


def _node_tag(scope, address):
    """Comparable only within this delivery. Keep raw network addresses out of tasks."""
    return hashlib.sha256(f"{scope}\0{address}".encode()).hexdigest()[:16]


def _spread_retry_peers(peers, scope, previous):
    """Avoid clustering retries on adjacent DNS records. Prefixes are
    scheduling hints only, never proof of a different upstream or egress.
    """
    def prefix(ip):
        return ipaddress.ip_address(ip).packed[:6 if ":" in ip else 2]

    tags = {ip: _node_tag(scope, ip) for ip in peers}
    failed = [ip for ip in peers if tags[ip] in previous]
    used = {prefix(ip) for ip in failed}
    fresh, others = [], []
    # Task-local ordering also varies retries across numbered redeliveries.
    for ip in sorted(peers, key=tags.get):
        if ip in failed:
            continue
        group = prefix(ip)
        (others if group in used else fresh).append(ip)
        used.add(group)
    return fresh + others + failed


def _upload_peers(address, retry, scope, previous):
    host, port = address
    # A whole family can be unreachable. Rotating a flat DNS answer may
    # then dial the same first reachable peer on every durable attempt.
    families = {}
    for family, _, _, _, endpoint in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        families.setdefault(family, {})[endpoint[0]] = None
    if not families:
        raise socket.gaierror()
    routes = []
    for addresses in families.values():
        peers = list(addresses)
        if scope and previous:
            routes.append(_spread_retry_peers(peers, scope, previous))
            continue
        start = retry % len(peers)
        routes.append(peers[start:] + peers[:start])
    # DNS membership may change, or an earlier TCP dial may have fallen
    # through to the next address. Prefer nodes not yet failed by this task.
    candidates = [ip for group in zip_longest(*routes) for ip in group if ip is not None]
    if scope and previous:
        candidates.sort(key=lambda ip: _node_tag(scope, ip) in previous)
    return candidates


def _dial_upload(address, timeout, source_address, *, retry, scope="", previous=()):
    """Vary the first CDN peer on retries. HTTPS still verifies the original hostname."""
    return _dial_peers(_upload_peers(address, retry, scope, previous), address[1], timeout, source_address)


def _dial_peers(candidates, port, timeout, source_address):
    deadline = time.monotonic() + timeout
    for peer in candidates:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError()
        try:
            return socket.create_connection((peer, port), min(remaining, 6), source_address)
        except OSError as exc:
            last = exc
    raise last


def _retry_connection(connection, retry, scope, previous, family, metrics):
    """Race TLS handshakes only. Neither worker receives the URL, headers or body."""
    host, port = connection.host, connection.port
    peers = _upload_peers((host, port), retry, scope, previous)
    fresh = [ip for ip in peers if (":" in ip) == (family == "ipv6")
             and _node_tag(scope, ip) not in previous][:2]
    if len(fresh) < 2:
        connection._create_connection = lambda addr, t, src: _dial_peers(peers, port, t, src)
        return connection

    metrics["tls_candidates"] = 2
    deadline = time.monotonic() + connection.timeout
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="weixin-cdn-tls")
    pending = {}
    winner = None
    try:
        for ip in fresh:
            candidate = HTTPSConnection(host, port, timeout=min(6, connection.timeout))
            candidate._create_connection = lambda addr, t, src, ip=ip: socket.create_connection((ip, port), t, src)
            pending[pool.submit(candidate.connect)] = candidate
        for future in as_completed(pending):
            try:
                future.result()
            except (OSError, HTTPException) as exc:
                last = exc
                continue
            winner = pending[future]
            connection.close()
            return winner
    finally:
        # Do not delay a usable connection behind a stalled one. A late
        # handshake still owns its socket until connect() returns.
        for future, candidate in pending.items():
            if candidate is not winner:
                future.add_done_callback(lambda _, conn=candidate: conn.close())
        pool.shutdown(wait=False, cancel_futures=True)

    remaining = [ip for ip in peers if ip not in fresh]
    budget = deadline - time.monotonic()
    if not remaining or budget <= 0:
        raise last
    connection.timeout = budget
    connection._create_connection = lambda addr, t, src: _dial_peers(remaining, port, t, src)
    return connection


def _cdn_error(headers):
    """Keep only local categories. Upstream text may include the signed URL."""
    hint = next((v for k, v in headers.items() if k.lower() == "x-error-message"), "")
    if not isinstance(hint, str) or not hint.strip():
        return "absent"
    hint = hint[:512].lower()
    for category, words in (
        ("timeout", ("timeout", "timed out", "deadline exceeded")),
        ("integrity", ("checksum", "md5 mismatch", "hash mismatch")),
        ("size", ("too large", "size limit", "length mismatch")),
        ("ticket", ("invalid signature", "signature mismatch", "expired")),
        ("read", ("read body", "read request", "unexpected eof")),
        ("busy", ("overload", "server busy", "rate limit")),
    ):
        if any(word in hint for word in words):
            return category
    return "other"


def _early_rejection(connection, metrics):
    """An upstream may send its final status while the body is still in flight."""
    if connection.sock is None:
        return None
    try:
        connection.sock.settimeout(1)
        response = connection.getresponse()
        if 400 <= response.status < 600:
            metrics["cdn_error"] = _cdn_error(getattr(response, "headers", {}))
            return response.status
    except (OSError, HTTPException):
        pass
    return None


def _failure_metrics(metrics, started, phase, exc, status):
    # Never serialize an exception message, URL, remote address or certificate.
    known = (ssl.SSLEOFError, ssl.SSLZeroReturnError, ssl.SSLCertVerificationError,
             ssl.SSLError, TimeoutError, socket.gaierror, ConnectionError, HTTPError, HTTPException, OSError)
    category = next((kind.__name__ for kind in known if isinstance(exc, kind)), "other")
    if isinstance(exc, TransportFailure) and status:
        category = None  # A returned HTTP status is not a socket exception.
    return {**metrics, "elapsed_ms": round((time.monotonic() - started) * 1000),
            "phase": phase, "exception": category, "http_status": status,
            "timed_out": isinstance(exc, TimeoutError)}


def retry_proxy_port():
    port = setting("weixin_upload_retry_port")
    return port if type(port) is int and 1 <= port <= 65535 else None


def repeated_stalled_upload(samples):
    """Only stop a redundant host retry with two independent slow write failures."""
    if len(samples) != 2:
        return False
    first, second = samples
    for sample in samples:
        if not (sample.get("route") == "host" and sample.get("endpoint") == "full"
                and sample.get("alternate_available") is False and sample.get("media_type") == 3
                and sample.get("phase") == "write" and sample.get("http_status") == 500
                and sample.get("local_tag") and sample.get("peer_tag")):
            return False
        fields = ("total_bytes", "completed_bytes", "write_budget_s", "elapsed_ms", "connect_ms")
        if any(type(sample.get(k)) is not int or sample[k] < 0 for k in fields):
            return False
        # sendall may have written part of the last chunk. Even counting it
        # in full, would this rate finish within the existing write budget?
        written = sample["completed_bytes"] + _CHUNK_BYTES
        duration = sample["elapsed_ms"] - sample["connect_ms"]
        if duration < 30_000 or not sample["write_budget_s"] or (
                written * sample["write_budget_s"] * 1000 >= sample["total_bytes"] * duration):
            return False
    return (first["local_tag"] == second["local_tag"] and first["peer_tag"] != second["peer_tag"]
            and first["total_bytes"] == second["total_bytes"] and retry_proxy_port() is None)


class WeixinHTTP:
    def __init__(self):
        self.local = local()

    def request(self, url, method, headers, body, timeout, *, limit, fallback, retry=0, scope="", previous=(),
                retry_family=None, report=None, numbered_recovery=False):
        target = urlsplit(url)
        proxy = getproxies().get('https') if not proxy_bypass(target.hostname) else None
        parsed_proxy = urlsplit(proxy) if proxy else None
        upload = method == 'POST' and headers.get('Content-Type') == 'application/octet-stream'
        route = "proxy" if parsed_proxy else "host"
        # Only a deployment-owned loopback CONNECT service may supply
        # another egress. The actual HTTPS request stays inside TLS.
        recovering = numbered_recovery or (retry and retry_family in ("ipv4", "ipv6"))
        if upload and not parsed_proxy and recovering and (port := retry_proxy_port()):
            parsed_proxy = urlsplit(f"http://127.0.0.1:{port}")
            route = "retry_proxy"
        started = time.monotonic()
        metrics = {"route": route, "io_timeout_s": timeout,
                   "total_bytes": len(body), "completed_bytes": 0} if upload else {}
        # urllib owns HTTPS-proxy TLS-in-TLS handling. Keep that supported path.
        if parsed_proxy and parsed_proxy.scheme != 'http':
            self.local.timing = {}
            try:
                return fallback(url, method, headers, body, timeout)
            except OSError as exc:
                status = exc.code if isinstance(exc, HTTPError) else None
                if status:
                    metrics["cdn_error"] = _cdn_error(exc.headers or {})
                failure = TransportFailure("proxy", f"http_{status}" if status else _reason(exc), status=status)
                if upload:
                    metrics["completed_bytes"] = None  # urllib owns the stream
                    failure.metrics = _failure_metrics(metrics, started, "proxy", exc, status)
                raise failure from None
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
                connection._create_connection = lambda addr, t, src: _dial_upload(
                    addr, t, src, retry=retry, scope=scope, previous=previous)
            if parsed_proxy:
                tunnel_headers = {}
                if parsed_proxy.username:
                    credentials = unquote(parsed_proxy.username) + ':' + unquote(parsed_proxy.password or '')
                    tunnel_headers['Proxy-Authorization'] = 'Basic ' + base64.b64encode(credentials.encode()).decode()
                connection.set_tunnel(target.hostname, target.port or 443, headers=tunnel_headers)
        connection.timeout = min(timeout, 15) if upload else timeout
        if upload:
            metrics.update(connect_timeout_s=connection.timeout, write_budget_s=_write_budget(len(body), timeout))
        phase = "connect"
        try:
            if (upload and not parsed_proxy and retry and scope and previous
                    and retry_family in ("ipv4", "ipv6")):
                connection = _retry_connection(connection, retry, scope, previous, retry_family, metrics)
            if connection.sock is None:
                connection.connect()
            if connection.sock is not None:
                connection.sock.settimeout(timeout)
            connected = time.monotonic()
            if upload:
                metrics["connect_ms"] = round((connected - started) * 1000)
                if scope and isinstance(connection.sock, socket.socket):
                    try:
                        metrics["local_tag"] = _node_tag(scope, connection.sock.getsockname()[0])
                        peer = _node_tag(scope, connection.sock.getpeername()[0])
                        metrics["proxy_tag" if parsed_proxy else "peer_tag"] = peer
                    except OSError:
                        pass  # A lost connection can already have no peer.
                family = getattr(connection.sock, "family", None)
                metrics["socket_family"] = {socket.AF_INET: "ipv4", socket.AF_INET6: "ipv6"}.get(family, "unknown")
            path = target.path or '/'
            if target.query:
                path += '?' + target.query
            phase = "write"
            if upload and len(body) > _CHUNK_BYTES:
                headers = {**headers, "Content-Length": str(len(body))}
                body = _upload_chunks(body, time.monotonic() + metrics["write_budget_s"], metrics)
            connection.request(method, path, body=body, headers=headers)
            if upload:
                written = time.monotonic()
                metrics["write_ms"] = round((written - connected) * 1000)
                metrics["completed_bytes"] = metrics["total_bytes"]
            phase = "response"
            response = connection.getresponse()
            if upload:
                metrics["response_wait_ms"] = round((time.monotonic() - written) * 1000)
            if not 200 <= response.status < 300 or (upload and response.status != 200):
                if upload:
                    metrics["cdn_error"] = _cdn_error(getattr(response, "headers", {}))
                raise TransportFailure(phase, f"http_{int(response.status)}", status=response.status)
            # The CDN receipt lives entirely in headers. Do not block on an
            # unrelated response body or reuse its socket for another request.
            phase = "body"
            data = b"" if upload else response.read(limit + 1)
            self.local.timing = {'connection_reused': reused,
                'connect_seconds': connected - started, 'http_seconds': time.monotonic() - connected}
            if upload and report is not None:
                report.update(metrics, elapsed_ms=round((time.monotonic() - started) * 1000),
                              http_status=response.status)
            return data, dict(response.headers)
        except Exception as exc:
            if not upload:
                pool.pop(key, None)
                connection.close()
            self.local.timing = {}
            if isinstance(exc, TransportFailure):
                if upload:
                    exc.metrics = _failure_metrics(metrics, started, phase, exc, exc.status)
                raise
            status = None
            if upload and phase == "write":
                metrics["write_ms"] = round((time.monotonic() - connected) * 1000)
            elif upload and phase == "response":
                metrics["response_wait_ms"] = round((time.monotonic() - written) * 1000)
            if upload and phase == "write" and isinstance(exc, ConnectionError | ssl.SSLError):
                status = _early_rejection(connection, metrics)
            failure = TransportFailure(phase, f"http_{status}" if status else _reason(exc), status=status)
            if upload:
                failure.metrics = _failure_metrics(metrics, started, phase, exc, status)
            raise failure from None
        finally:
            if upload:
                connection.close()


HTTP = WeixinHTTP()
