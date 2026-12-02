"""In-process dispatch through the declared Society operation contracts."""
from __future__ import annotations

import inspect
from contextlib import nullcontext
from importlib import import_module
from typing import Any

from management_common.operation.errors import failure_payload
from management_common.service_rpc import json_value
from . import invariant_locks
from .contracts import DOMAIN_METHODS, SOCIETY_SERVICE_SCHEMA, Operation, operation_contract
from .resident.membership import resident_aggregate_lineage_id


def _domain_handler(domain: str, method: str, *, importer=import_module) -> Any:
    operation = operation_contract(domain, method)
    return getattr(importer(operation.implementation), method)


def _bind_domain_call(
    domain: str, method: str, args: object, kwargs: object, *, handler_lookup=_domain_handler,
) -> tuple[Any, inspect.BoundArguments]:
    if domain not in DOMAIN_METHODS or method not in DOMAIN_METHODS[domain]:
        raise ValueError(f"unsupported SocietyService call: {domain}.{method}")
    if not isinstance(args, list) or not isinstance(kwargs, dict):
        raise ValueError("domain call args/kwargs are invalid")
    handler = handler_lookup(domain, method)
    signature = inspect.signature(handler)
    try:
        bound = signature.bind(*args, **kwargs)
    except TypeError as exc:
        raise ValueError(f"invalid arguments for {domain}.{method}: {exc}") from exc
    bound.apply_defaults()
    return handler, bound


def _operation_lineage_id(operation: Operation, bound: inspect.BoundArguments, *, membership=resident_aggregate_lineage_id) -> str:
    target = operation.target_id(bound.arguments)
    if operation.scope == "resident":
        return membership(target) if target else ""
    if operation.scope == "lineage":
        return target
    return ""


def _invoke_domain(operation: Operation, handler: Any, bound: inspect.BoundArguments) -> Any:
    result = handler(*bound.args, **bound.kwargs)
    if operation.result:
        from .result_contracts import validate_result
        validate_result(operation.result, result)
    return result


def _error_payload(exc: Exception) -> dict[str, Any]:
    return json_value(failure_payload(exc))


class LocalDomain:
    def __init__(self, domain: str, *, bind_call=_bind_domain_call, resolve_scope=_operation_lineage_id,
                 diagnostics=invariant_locks.diagnostic_scope) -> None:
        self._domain = domain
        self._bind_call = bind_call
        self._resolve_scope = resolve_scope
        self._diagnostics = diagnostics

    def __getattr__(self, method: str):
        if method not in DOMAIN_METHODS[self._domain]:
            raise AttributeError(f"unsupported {self._domain} method: {method}")
        def invoke(*args: Any, **kwargs: Any) -> Any:
            target, bound = self._bind_call(self._domain, method, list(args), kwargs)
            operation = operation_contract(self._domain, method)
            try:
                lineage_id = self._resolve_scope(operation, bound)
                state_scope = (
                    self._diagnostics(
                        lineage_id, f"{self._domain}.{method}",
                    ) if lineage_id else nullcontext()
                )
                with state_scope:
                    return _invoke_domain(operation, target, bound)
            except Exception as exc:
                from management_portal.resources.errors import ResourceServiceUnavailable
                if not isinstance(exc, ResourceServiceUnavailable):
                    raise
                from .transport import SocietyServiceClient

                SocietyServiceClient._raise_remote_error(_error_payload(exc))

        return invoke


class LocalDomainClient:
    """In-process facade reserved for the SocietyService process and tests."""

    def __init__(self, make_domain=LocalDomain) -> None:
        self.resident = make_domain("resident")
        self.workspace = make_domain("workspace")
        self.project = make_domain("project")
        self.lineage = make_domain("lineage")
        self.projection = make_domain("projection")
        self.service_invocation = make_domain("service_invocation")

    @staticmethod
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "schema": SOCIETY_SERVICE_SCHEMA,
            "mode": "in_process",
        }
