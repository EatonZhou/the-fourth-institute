from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any, Mapping

from management_portal.execution.providers.catalog import AGENT_PROVIDERS, provider_name
from management_portal.execution.accounts.accounts import resolve_account_configuration

from ..domain_ports import execution_port
from .default_backend import has_session_binding


class BoundCapabilityRecord(dict[str, Any]):
    """Transient Provider input. The session is never a public Resident field.

    Media-aware Providers call execution_account with the record they receive
    while projecting capabilities. Keep the already read binding (including
    an empty one) local to this call, without trusting a serialized field.
    """

    def __init__(self, record: Mapping[str, Any], binding: Mapping[str, Any]) -> None:
        super().__init__(record)
        self.binding = binding


PERSISTED_SESSION_FIELDS = frozenset({
    "backend_binding",
    "backend_session_id",
    "codex_session_path",
    "codex_thread_id",
    "forkedFromId",
    "sessionId",
    "session_history",
})


def session_id(value: object) -> str:
    clean = str(value or "").strip()
    if not clean or len(clean) > 160:
        return ""
    if not re.fullmatch(r"[A-Za-z0-9._:-]+", clean):
        return ""
    return clean


def backend_name(record: Mapping[str, Any]) -> str:
    return provider_name(record.get("backend"))


def execution_backend(record: Mapping[str, Any]) -> str:
    return backend_name(record)


def execution_provider(record: Mapping[str, Any]) -> str:
    if execution_backend(record) == "provider_api":
        return str(record.get("backend_route_id") or "").strip()
    provider = AGENT_PROVIDERS.get(execution_backend(record))
    return provider.provider if provider else execution_backend(record)


def backend_label(record: Mapping[str, Any]) -> str:
    if execution_backend(record) == "provider_api":
        provider_id = execution_provider(record)
        return provider_id or "Model API"
    provider = AGENT_PROVIDERS.get(execution_backend(record))
    # A deleted Resident may have no backend left.
    return provider.label if provider else "未知"


def execution_binding_id(
    record: Mapping[str, Any],
) -> str:
    resident_id = str(record.get("resident_id") or "").strip()
    if not resident_id:
        raise ValueError("resident_id missing for execution binding")
    return f"resident:{resident_id}"


def validate_resident_session_identity(record: Mapping[str, Any]) -> None:
    stale = sorted(_persisted_session_paths(record))
    if stale:
        raise ValueError(
            "Resident record contains persisted Agent session fields: "
            + ", ".join(stale)
        )


def _persisted_session_paths(
    value: object,
    prefix: str = "",
) -> set[str]:
    paths: set[str] = set()
    if isinstance(value, Mapping):
        for raw_key, item in value.items():
            key = str(raw_key)
            path = f"{prefix}.{key}" if prefix else key
            lowered = key.lower()
            if (
                key in PERSISTED_SESSION_FIELDS
                or lowered == "session_id"
                or lowered.endswith("_session_id")
                or lowered.endswith("_thread_id")
            ):
                paths.add(path)
                continue
            paths.update(_persisted_session_paths(item, path))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            paths.update(
                _persisted_session_paths(item, f"{prefix}[{index}]")
            )
    return paths


def record_session_id(record: Mapping[str, Any]) -> str:
    try:
        binding_id = execution_binding_id(record)
    except ValueError:
        return ""
    return _stored_session_id(binding_id)


def session_record(
    record: Mapping[str, Any],
    *, expected_binding: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return execution_port.sessions().provider_binding(
        execution_binding_id(record), expected_binding=expected_binding,
    )


def session_record_for_binding(binding_id: object) -> dict[str, Any]:
    clean_binding_id = str(binding_id or "").strip()
    if not clean_binding_id:
        return {}
    return execution_port.sessions().provider_binding(clean_binding_id)


def session_routes_for_bindings(
    binding_ids: Iterable[object],
) -> dict[str, dict[str, Any]]:
    return execution_port.sessions().provider_binding_routes(binding_ids)




def account_id(
    record: Mapping[str, Any],
    *,
    binding: Mapping[str, Any] | None = None,
) -> str:
    return str(execution_account(record, binding).get("account_id") or "other")




def delete_session_identity(
    record: Mapping[str, Any],
    *, expected_provider_session_ref: str = "",
) -> None:
    execution_port.sessions().release_session(
        execution_binding_id(record), expected_provider_session_ref=expected_provider_session_ref,
    )
    # ClearContext returns before this durable cleanup finishes. A header may
    # still hold the old session, so publish after the binding is actually gone.
    from ..changes import resident_changed

    resident_changed(record.get("resident_id"), scope="identity")


def replace_with_prepared_session(
    record: Mapping[str, Any],
    prepared_binding_id: object,
    *,
    expected_binding: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return execution_port.sessions().replace_session(
        execution_binding_id(record),
        str(prepared_binding_id or "").strip(),
        expected_binding=expected_binding,
    )


def restore_replaced_session(
    record: Mapping[str, Any],
    replacement: Mapping[str, Any],
) -> dict[str, Any]:
    return execution_port.sessions().restore_session(
        execution_binding_id(record), replacement,
    )


def discard_prepared_session(prepared_binding_id: object) -> None:
    execution_port.sessions().release_session(
        str(prepared_binding_id or "").strip()
    )


def _stored_session_id(binding_id: str) -> str:
    session = session_record_for_binding(binding_id)
    return session_id(session.get("backend_session_id"))


def execution_account(record: Mapping[str, Any], binding: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Resolve public identity through ExecutionService, never infer it from a backend name."""
    if binding is None and isinstance(record, BoundCapabilityRecord):
        binding = record.binding
        # This filtered identity omits private routes. An empty session must
        # not select an unrelated subscription just to display capabilities.
        if not has_session_binding(binding):
            raise ValueError("Session has no bound execution account")
    session = session_record(record) if binding is None else binding
    from .default_backend import configuration
    configured = configuration(record, session)
    if configured:
        record = {**record, "backend": configured["backend"], "backend_route_id": configured["backend_route_id"]}
    bound = has_session_binding(session)
    options = record.get("backend_binding") or {}
    return resolve_account_configuration(
        *execution_account_key(record, session), bound=bound,
        runtime_options={} if bound else {
            "provider_profile": record.get("provider_profile") or options.get("provider_profile") or "",
        },
    )


def execution_account_projection(record: Mapping[str, Any], binding: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Project an available account without requiring execution readiness.

    Missing site configuration must not hide Resident history or settings.
    Execution callers continue to use execution_account and its strict resolver.
    """
    try:
        return execution_account(record, binding)
    except (ValueError, KeyError):
        return {}


def resident_account_key(record: Mapping[str, Any], binding: Mapping[str, Any]) -> tuple[str, str]:
    """Return the backend and route used for Resident settings and account grants."""
    backend = execution_backend(record)
    if backend == "provider_api":
        return backend, execution_provider(record)
    if has_session_binding(binding):
        # A Session owns the entire native route, including an empty service route.
        return str(binding.get("provider") or execution_provider(record)).strip(), str(
            binding.get("backend_route_id") or ""
        ).strip()
    return execution_provider(record), str(record.get("backend_route_id") or "").strip()


def execution_account_key(record: Mapping[str, Any], binding: Mapping[str, Any]) -> tuple[str, str]:
    """A Model API route selects the provider itself. Only native providers have another route."""
    backend, route = resident_account_key(record, binding)
    return (route, "") if backend == "provider_api" else (backend, route)


def execution_account_route(record: Mapping[str, Any], binding: Mapping[str, Any]) -> str:
    return execution_account_key(record, binding)[1]


def turn_allows_subagents(record: Mapping[str, object], job: Mapping[str, object], settings: Mapping[str, object]) -> bool:
    """The turn's subagent switch: the Resident's setting, where its Provider can start subagents."""

    definition = AGENT_PROVIDERS.get(execution_backend(record))
    value = bool(job.get("allow_subagents", settings.get("allow_subagents", False)))
    return definition is not None and definition.allows_subagents({"allow_subagents": value})
