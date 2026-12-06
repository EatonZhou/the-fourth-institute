"""Plan preserving session operations without running a model or rebinding."""
from __future__ import annotations


from management_common.canonical_json import canonical_json_digest
from ..domain_ports import execution_port


def digest(value):
    return canonical_json_digest(value, allow_nan=False)


def configuration_version(record):
    # Lifecycle timestamps/intake/work changes are not configuration changes.
    return digest({key: record.get(key) for key in (
        "backend", "backend_route_id", "execution_settings", "harness_config",
    )})


def request_signature(body):
    excluded = {"idempotency_key"}
    if body.get("auto_recover_account") is True:
        # These fields are resolved once on admission and stored for continuation.
        excluded.update(("target_provider", "target_account", "model", "reasoning_effort"))
    return digest({**{key: value for key, value in body.items() if key not in excluded},
                   "operation": body.get("operation") or "restart",
                   "context_strategy": body.get("context_strategy") or "preserve",
                   "active_execution_policy": body.get("active_execution_policy") or "wait",
                   "resume_failed_input": body.get("resume_failed_input", False)})


def check_replay(state, body):
    if state.get("request_signature") != request_signature(body):
        raise ValueError("Session operation id refers to a different request")


def preservation_capabilities():
    return execution_port.context_preservation_capabilities()


def context_options(source, target_provider, target_route, *, has_context):
    return [{"id": "preserve", "label": "完整上下文", "enabled": True,
             "description": "继承当前有效上下文，保留对话和工具过程。"}]
