"""Execution policy and readiness facts for a successor Provider turn."""
from dataclasses import replace
import hashlib
import time

from management_portal.execution.contracts import ExecutionRequest
from management_portal.execution.harness.capabilities import ERROR_CONTINUATION
from management_portal.execution.harness.core import ProviderErrorRecoveryPolicy
from management_portal.execution.harness.settings import normalize_agent_harness_settings
from management_portal.execution.providers.catalog import AGENT_PROVIDERS
from management_portal.execution.providers.egress import egress_state
from management_portal.execution.providers.continuation import (
    PROVIDER_CONTINUATION_WAIT_SECONDS, EGRESS_BLOCK_CONTINUE_ATTEMPTS,
    EGRESS_BLOCK_WAIT_SECONDS, EGRESS_PROBE_INTERVAL_SECONDS,
)


def successor_request(request, facts):
    reason = facts.get("reason")
    if (facts.get("can_continue") is not True or type(facts.get("input_received")) is not bool
            or request.operation != "turn" or not request.session.binding_id
            or (request.runtime_options.get("execution_constraints") or {}).get("text_only")):
        return None
    definition = AGENT_PROVIDERS[request.provider]
    previous = request.runtime_options.get("execution_continuation") or {}
    if previous.get("reason") == "antigravity_bad_request":
        return None
    counts = dict(previous.get("counts") or {})
    successor = facts.get("successor_turn_id") or ""
    import_retry = reason == "import_context_overflow"
    if reason == "antigravity_bad_request":
        if (request.provider != "antigravity" or successor or not facts["input_received"]
                or facts.get("tools_started") is not True or not facts.get("continuation_key")
                or request.metadata.get("business_type") != "resident"
                or not request.metadata.get("user_message_id")
                or request.session.binding_id != f"resident:{request.agent_id}"):
            return None
    if import_retry:
        if request.provider != "codex" or successor or not facts.get("import_segments") or not facts.get("rejected_session"):
            return None
    elif successor:
        if not definition.provider_starts_successor or successor == previous.get("successor_turn_id"):
            return None
    else:
        if ERROR_CONTINUATION not in definition.harness_capabilities(request.session.backend_route_id):
            return None
        if reason in {"provider_system_error", "egress_blocked", "egress_unreachable", "antigravity_bad_request"}:
            settings = normalize_agent_harness_settings(request.runtime_options.get("agent_harness"))
            if not settings["features"]["provider_error_continue"]["enabled"]:
                return None
        if reason in {"egress_blocked", "egress_unreachable"}:
            key, limit = "egress", EGRESS_BLOCK_CONTINUE_ATTEMPTS
        elif reason == "antigravity_bad_request":
            key, limit = "bad_request", 1
        elif reason == "provider_system_error":
            key, limit = "provider_error", ProviderErrorRecoveryPolicy().max_continue_attempts
        elif reason == "remote_compact_overflow":
            key, limit = "compact_overflow", 1
        elif reason in {"missing_final_response", "turn_interrupted", "worker_handover"}:
            key, limit = "interrupted", 2
        else:
            return None
        if counts.get(key, 0) >= limit:
            return None
        counts[key] = counts.get(key, 0) + 1
    continuation = {**facts, "predecessor_execution_id": request.execution_id,
                    "successor_turn_id": successor, "counts": counts}
    identity = "execution-" + hashlib.sha256(("provider-turn:" + request.execution_id).encode()).hexdigest()[:24]
    options = {**request.runtime_options, "execution_id": identity, "execution_continuation": continuation}
    metadata = {**request.metadata, "execution_id": identity, "execution_continuation": continuation}
    metadata.pop(definition.session_reset_key, None)
    received = facts["input_received"]
    if import_retry:
        # Keep the (possibly large) frozen reference list only in the seed.
        continuation.pop("import_segments")
        metadata[definition.session_reset_key] = facts["rejected_session"]
        metadata["fork_context_input"] = {**(metadata.get("fork_context_input") or {}),
                                          "segments": facts["import_segments"]}
        # The rejected thread can have recorded the input. The successor is a
        # fresh thread whose seed ends before that input.
        received = False
    elif received or successor:
        for name in ("input_variants", "fork_context_input", "resident_carried_infos"):
            metadata.pop(name, None)
    prompt = "continue" if received else request.prompt
    if reason == "antigravity_bad_request":
        prompt = (
            "上一轮在调用工具后遇到 HTTP 400。请在原会话继续原任务，遵守原有授权和通知限制。"
            "先核对执行记录、已有产物和操作回执，复用已创建的资源和子 Resident。"
            "不要重复创建、发消息或执行已生效的操作。只继续未完成的部分。"
            "如果无法确认操作是否已生效，停下并向用户说明。"
        )
    elif (received and not successor and reason == "missing_final_response"
            and request.provider == "codex" and metadata.get("business_type") == "resident"):
        prompt = (
            "上一轮已结束，Portal 未收到最终答复。沿用已有工具结果，只继续未完成的工作。"
            "不要因本次恢复重复领取任务、执行已完成的操作或发送消息。"
            "若已完成或已确认无事可做，请用本轮最终答复简短记录结果。"
            "原任务要求不另行回信或通知时，保持该要求，不调用消息投递工具。"
        )
    return replace(request, execution_id=identity, correlation_id=identity, runtime_options=options,
                   metadata=metadata, prompt=prompt,
                   input_media=() if received or successor else request.input_media).validate()


def continuation_readiness(provider, route, facts, ended_at, *, process_only=False):
    """Return ready, expired, or the delay and phase for the next probe."""
    now = time.time()
    reason = facts["reason"]
    if not process_only:
        upstream = facts.get("upstream") if reason in {"egress_blocked", "egress_unreachable"} else ""
        if upstream and egress_state(upstream) != "allowed":
            remaining = ended_at + EGRESS_BLOCK_WAIT_SECONDS - now
            if remaining <= 0:
                return {"state": "expired"}
            return {"state": "waiting", "delay": min(EGRESS_PROBE_INTERVAL_SECONDS, remaining)}
        if reason in {"provider_system_error", "antigravity_bad_request"}:
            remaining = ended_at + ProviderErrorRecoveryPolicy().continue_delay_seconds - now
            if remaining > 0:
                return {"state": "waiting", "delay": remaining}
    probe = AGENT_PROVIDERS[provider].runtime_adapter().continuation_process_ready
    if probe(route):
        return {"state": "ready"}
    return {"state": "waiting_process", "delay": 5, "timeout": PROVIDER_CONTINUATION_WAIT_SECONDS}
