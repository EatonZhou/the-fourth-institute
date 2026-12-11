"""Shared message authentication for Portal's local service sockets."""
from __future__ import annotations
from management_common.runtime_configuration import configuration

from management_common.canonical_json import canonical_json
import hashlib
import hmac
import os
import secrets
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any, Mapping

from .instance.manifest import instance_runtime_root
from .file.permissions import create_private_file, ensure_private_directory, read_private_bytes

# Readers authenticate the received tag; new requests use the current namespace.
RPC_AUTH_SCHEMA = "tfi.resource-rpc-auth"
RPC_AUTH_MAX_AGE_SECONDS = 30

def rpc_signing_key_file(
    *,
    socket_path: Path | str | None = None,
    platform: str | None = None,
) -> Path:
    return configuration().rpc_signing_key_file(socket_path)


def load_rpc_signing_key(
    *,
    required: bool,
    create: bool = False,
    path: Path | None = None,
    platform: str | None = None,
) -> bytes | None:
    key_path = path or rpc_signing_key_file()
    try:
        key = read_private_bytes(key_path)
    except FileNotFoundError:
        if not create:
            if required:
                raise RuntimeError("Portal RPC signing key is unavailable")
            return None
        ensure_private_directory(key_path.parent)
        generated = secrets.token_bytes(32)
        try:
            with create_private_file(key_path) as stream:
                stream.write(generated)
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError:
            key = read_private_bytes(key_path)
        else:
            key = generated
    except OSError as exc:
        if required:
            raise RuntimeError(
                "Portal RPC signing key is unavailable"
            ) from exc
        return None
    try:
        permissions = key_path.stat().st_mode & 0o777
    except OSError as exc:
        raise RuntimeError(
            "Portal RPC signing key metadata is unavailable"
        ) from exc
    # Windows st_mode reflects the read-only attribute, not NTFS ACLs; the
    # private-file helpers verify the ACL when the key is created and read.
    if (platform or sys.platform) != "win32" and permissions & 0o077:
        raise RuntimeError(
            "Portal RPC signing key permissions are too broad"
        )
    if len(key) < 32:
        raise RuntimeError("Portal RPC signing key must be at least 32 bytes")
    return key


def _signature_payload(
    method: str,
    params: Mapping[str, Any],
    *,
    actor: str,
    issued_at: int,
    nonce: str,
    schema: str = RPC_AUTH_SCHEMA,
) -> bytes:
    params_bytes = canonical_json(dict(params)).encode("utf-8")
    payload = {
        "schema": schema,
        "method": str(method or ""),
        "actor": str(actor or "").strip(),
        "issued_at": int(issued_at),
        "nonce": str(nonce or ""),
        "params_sha256": hashlib.sha256(params_bytes).hexdigest(),
    }
    return canonical_json(payload).encode("utf-8")


def sign_rpc_auth(
    key: bytes,
    method: str,
    params: Mapping[str, Any],
    *,
    actor: str,
    issued_at: int | None = None,
    nonce: str = "",
) -> dict[str, Any]:
    timestamp = int(time.time()) if issued_at is None else int(issued_at)
    request_nonce = str(nonce or secrets.token_hex(16))
    signature = hmac.new(
        key,
        _signature_payload(
            method,
            params,
            actor=actor,
            issued_at=timestamp,
            nonce=request_nonce,
        ),
        hashlib.sha256,
    ).hexdigest()
    return {
        "schema": RPC_AUTH_SCHEMA,
        "actor": str(actor or "").strip(),
        "issued_at": timestamp,
        "nonce": request_nonce,
        "signature": signature,
    }


def verify_rpc_auth(
    key: bytes,
    method: str,
    params: Mapping[str, Any],
    raw_auth: object,
    *,
    now: int | None = None,
) -> tuple[str, str, int]:
    if not isinstance(raw_auth, dict):
        raise PermissionError("authenticated RPC actor required")
    schema = raw_auth.get("schema")
    if not isinstance(schema, str):
        raise PermissionError("invalid Portal RPC authentication")
    actor = str(raw_auth.get("actor") or "").strip()
    nonce = str(raw_auth.get("nonce") or "").strip()
    signature = str(raw_auth.get("signature") or "").strip()
    try:
        issued_at = int(raw_auth.get("issued_at"))
    except (TypeError, ValueError) as exc:
        raise PermissionError("invalid Portal RPC authentication") from exc
    current = int(time.time()) if now is None else int(now)
    if (
        not nonce
        or len(nonce) > 128
        or abs(current - issued_at) > RPC_AUTH_MAX_AGE_SECONDS
    ):
        raise PermissionError("invalid Portal RPC authentication")
    expected = hmac.new(
        key,
        _signature_payload(
            method,
            params,
            actor=actor,
            issued_at=issued_at,
            nonce=nonce,
            schema=schema,
        ),
        hashlib.sha256,
    ).hexdigest()
    if not signature or not hmac.compare_digest(expected, signature):
        raise PermissionError("invalid Portal RPC authentication")
    return actor, nonce, issued_at



def request_auth(method: str, params: Mapping[str, Any], *, socket_path: Path, actor: str = "") -> dict[str, Any]:
    key = load_rpc_signing_key(required=True, path=rpc_signing_key_file(socket_path=socket_path))
    return sign_rpc_auth(key, method, params, actor=actor)


class RpcAuthenticator:
    """One receiving service owns signature and replay validation for its socket."""

    def __init__(self, socket_path: Path, *, key: bytes | None = None):
        self.key = key if key is not None else load_rpc_signing_key(required=True, create=True,
                                        path=rpc_signing_key_file(socket_path=socket_path))
        self._nonces = {}
        self._expirations = deque()
        self._pruner = deque([None])

    def _expire(self, current):
        try:
            expires, _ = self._expirations[0]
        except IndexError:
            return
        if expires >= current:
            return
        try:
            self._pruner.popleft()
        except IndexError:
            return  # Another verifier owns expiry. Admission remains independent.
        try:
            while self._expirations and self._expirations[0][0] < current:
                _, nonce = self._expirations.popleft()
                del self._nonces[nonce]
        finally:
            self._pruner.append(None)

    def authenticate(self, method: str, params: Mapping[str, Any], auth: object) -> str:
        current = int(time.time())
        actor, nonce, issued_at = verify_rpc_auth(self.key, method, params, auth, now=current)
        self._expire(current)
        ticket = object()
        if self._nonces.setdefault(nonce, ticket) is not ticket:
            raise PermissionError("replayed Portal RPC authentication")
        admitted_at = int(time.time())
        self._expirations.append((max(admitted_at, issued_at) + RPC_AUTH_MAX_AGE_SECONDS, nonce))
        if abs(admitted_at - issued_at) > RPC_AUTH_MAX_AGE_SECONDS:
            raise PermissionError("invalid Portal RPC authentication")
        return actor
