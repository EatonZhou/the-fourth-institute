from __future__ import annotations

from pathlib import Path
from typing import Any

from management_common.service.socket import SERVICE_RESTART_WAIT_SECONDS
from management_common.operation.errors import OperationError
from management_common.service_rpc import ExchangeError, exchange

from .config import execution_service_socket


DEFAULT_REQUEST_TIMEOUT_SECONDS = 90.0
CONTROL_REQUEST_TIMEOUT_SECONDS = 15.0


class ExecutionServiceUnavailable(OperationError):
    """ExecutionService cannot accept an RPC request at its configured endpoint."""

    code = "execution.unavailable"
    http_status = 503
    error_code = "execution_rpc_unavailable"

    @property
    def error_details(self) -> dict[str, Any]:
        return {"source": "execution_rpc", "commit_state": "not_committed"}

    def failure_payload(self) -> dict[str, Any]:
        # Keep endpoint diagnostics in the local exception, not the public RPC/HTTP envelope.
        return {**super().failure_payload(), "message": "ExecutionService is unavailable"}


class ExecutionResponseUnknown(OperationError):
    """The connection accepted a request but its result was not observed."""

    error_code = "execution_rpc_response_unknown"

    @property
    def error_details(self) -> dict[str, Any]:
        return {"source": "execution_rpc", "commit_state": "unknown"}


class ExecutionClaimOwnershipLost(RuntimeError):
    """The Scheduler fenced this Worker out of an Execution claim."""


class ExecutionServiceClient:
    def __init__(
        self,
        socket_path: Path | str | None = None,
        *,
        timeout: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
        restart_wait: float = SERVICE_RESTART_WAIT_SECONDS,
    ) -> None:
        self.restart_wait = max(0.0, float(restart_wait))
        if socket_path is not None:
            self.socket_paths = (Path(socket_path),)
        else:
            self.socket_paths = (execution_service_socket(),)
        self.socket_path = self.socket_paths[0]
        self.timeout = max(0.1, float(timeout))

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
        retry_on_unavailable: bool = True,
        restart_wait: float | None = None,
    ) -> Any:
        # The instance has one ExecutionService shared by its Web deployments.
        socket_paths = self.socket_paths if retry_on_unavailable else self.socket_paths[:1]
        if not socket_paths:
            raise ExecutionServiceUnavailable("ExecutionService has no endpoint")
        return self._request_at(
            socket_paths,
            method,
            params,
            timeout=timeout,
            restart_wait=self.restart_wait if restart_wait is None else restart_wait,
        )

    def _request_at(
        self,
        socket_paths: tuple[Path, ...],
        method: str,
        params: dict[str, Any] | None,
        *,
        timeout: float | None,
        restart_wait: float,
    ) -> Any:
        response_timeout = self.timeout if timeout is None else max(0.1, float(timeout))
        params = params or {}
        try:
            return exchange("execution", socket_paths, str(method or ""), params,
                            actor=str(params.get("actor") or ""), timeout=response_timeout,
                            connect_timeout=min(response_timeout, CONTROL_REQUEST_TIMEOUT_SECONDS),
                            restart_wait=restart_wait)
        except ExchangeError as exc:
            if exc.commit_state == "not_committed":
                raise ExecutionServiceUnavailable(str(exc), retryable=True, commit_state="not_committed") from exc
            raise ExecutionResponseUnknown(str(exc)) from exc
        except OperationError as exc:
            from .accounts.types import AccountChoiceRequired
            if exc.code == AccountChoiceRequired.code:
                raise AccountChoiceRequired(str(exc)) from exc
            error = {"operation.not_found": KeyError, "operation.invalid": ValueError,
                     "operation.forbidden": PermissionError, "execution.claim_lost": ExecutionClaimOwnershipLost}.get(exc.code)
            if error and exc.failure_payload()["commit_state"] == "not_committed":
                raise error(str(exc)) from exc
            raise

    def health(self) -> dict[str, Any]:
        result = self.request(
            "health", timeout=min(self.timeout, CONTROL_REQUEST_TIMEOUT_SECONDS),
            restart_wait=0,
        )
        return result if isinstance(result, dict) else {}
