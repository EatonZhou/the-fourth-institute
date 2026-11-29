"""Signed transport for Society RPCs, independent of the Society owner."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .instance_manifest import instance_runtime_root
from .operation_errors import OperationError
from .service_rpc import ExchangeError, exchange
from .service_socket import SERVICE_RESTART_WAIT_SECONDS


def society_service_socket() -> Path:
    configured = str(os.getenv("PORTAL_SOCIETY_SERVICE_SOCKET", "") or "").strip()
    return Path(configured) if configured else instance_runtime_root() / "s/society-service.sock"


def request_society(
    socket_path: Path,
    method: str,
    params: dict[str, Any],
    *,
    timeout: float,
    restart_wait: float,
) -> Any:
    try:
        return exchange("society", socket_path, method, params, timeout=timeout, restart_wait=restart_wait)
    except ExchangeError as exc:
        raise OperationError(str(exc), code="lineage.busy" if exc.code == "rpc.busy" else "lineage.unavailable",
                             retryable=exc.retryable, http_status=503, commit_state=exc.commit_state) from exc


def _resident_call(name: str, kwargs: dict[str, str], *, timeout: float, restart_wait: float) -> dict[str, Any]:
    try:
        result = request_society(
            society_service_socket(), "domain.call", {"domain": "resident", "name": name, "args": [], "kwargs": kwargs},
            timeout=timeout, restart_wait=restart_wait,
        )
    except OperationError as error:
        if error.code == "operation.forbidden":
            raise PermissionError(str(error)) from error
        if error.code == "operation.not_found":
            raise KeyError(str(error)) from error
        if error.code == "operation.invalid":
            raise ValueError(str(error)) from error
        raise
    if not isinstance(result, dict):
        raise OperationError("SocietyService returned an invalid domain result", code="contract.invalid_result")
    return result


def resolve_input_execution(*, actor: str, resident_id: str, message_id: str) -> dict[str, Any]:
    return _resident_call(
        "resolve_input_execution", {"actor": actor, "resident_id": resident_id, "message_id": message_id},
        timeout=10, restart_wait=0,
    )


def prepare_provider_runtime_update(*, provider: str, update_id: str) -> dict[str, Any]:
    result = _resident_call(
        "prepare_provider_runtime_update", {"provider": provider, "update_id": update_id},
        timeout=30, restart_wait=SERVICE_RESTART_WAIT_SECONDS,
    )
    count = result.get("prepared")
    if type(count) is not int or count < 0:
        raise OperationError("SocietyService returned an invalid maintenance receipt", code="contract.invalid_result")
    return result
