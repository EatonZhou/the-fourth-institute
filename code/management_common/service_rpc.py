"""Single-request local service RPC. Only connection establishment may retry."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import closing
import json
from pathlib import Path
import secrets

from . import rpc_auth
from .operation_errors import OperationError, remote_failure
from .service_socket import connect_service


class ExchangeError(OperationError):
    """Local transport failure, distinguishable from errors returned by the owner."""

    http_status = 503


def json_value(value):
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [json_value(item) for item in value]
    return value


def exchange(service, paths, method, params, *, timeout, restart_wait, connect_timeout=None,
             actor="", sign=None, read_result=None):
    request_id = f"{service}-service-{secrets.token_hex(10)}"
    try:
        connection, path = connect_service(
            paths, timeout=timeout if connect_timeout is None else connect_timeout,
            restart_wait=restart_wait,
        )
    except OSError as exc:
        raise ExchangeError(f"{service} connection failed: {exc}", code="rpc.unavailable",
                            retryable=True, commit_state="not_committed") from exc
    with closing(connection):
        if connect_timeout is not None:
            connection.settimeout(timeout)
        if sign is None:
            auth = rpc_auth.request_auth(method, params, socket_path=path, actor=actor)
        else:
            auth = sign(method, params, actor)
        payload = {"id": request_id, "method": method, "params": params}
        if auth is not None:
            payload["auth"] = auth
        request = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
        try:
            connection.sendall(request)
            with closing(connection.makefile("rb")) as stream:
                raw = stream.readline()
                if not raw:
                    raise ExchangeError(f"{service} closed the connection without a response", code="rpc.unknown")
                response = json.loads(raw)
                if (not isinstance(response, dict) or response.get("id") != request_id
                        or type(response.get("ok")) is not bool):
                    raise ExchangeError(f"{service} returned an invalid response envelope", code="rpc.unknown")
                if response["ok"]:
                    return read_result(response, stream) if read_result else response.get("result")
        except TimeoutError as exc:
            raise ExchangeError(f"{service} response timed out", code="rpc.busy") from exc
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ExchangeError(f"{service} response unavailable: {exc}", code="rpc.unknown") from exc
    raise remote_failure(response.get("error"))
