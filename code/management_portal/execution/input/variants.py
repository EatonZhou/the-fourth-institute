"""Choose one authorized text representation once, at final dispatch.

The business owns material authorization/lifetime. Execution owns policy,
selection and recovery; it never reads files or retries with another input.
"""
from management_common.canonical_json import canonical_json
from dataclasses import replace
import hashlib
from .variant_contract import validate_input_variants

from ..local_file_read import assess_local_file_read


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _fingerprint(request, spec):
    return _sha(canonical_json({"full_prompt": request.prompt, "alternatives": spec}))


def select_input_variant(invocation, context):
    spec = validate_input_variants(invocation.request)
    if spec is None:
        from .variant_trace import trace_invocation
        trace_invocation('decision', invocation, context)
        return invocation
    request = invocation.request
    fingerprint = _fingerprint(request, spec)
    frozen = context.current_input_variant()
    if frozen is None:
        frozen = invocation.recovery_checkpoint.get("input_variant")
    if frozen is not None:
        if (not isinstance(frozen, dict)
                or frozen.get("execution_id") != request.execution_id
                or frozen.get("input_fingerprint") != fingerprint
                or frozen.get("selected") not in ("path", "full")
                or not isinstance(frozen.get("user_prompt"), str)
                or frozen.get("user_prompt_sha256") != _sha(frozen["user_prompt"])):
            raise ValueError("Input variant checkpoint does not match this execution")
        policy = frozen.get("policy")
        if (not isinstance(policy, dict) or policy.get("scope") != "policy"
                or policy.get("status") not in ("available", "blocked", "unknown")
                or not isinstance(policy.get("reason"), str) or not policy["reason"]
                or (frozen["selected"] == "path" and (
                    request.service_type != "agent_session" or policy["status"] != "available"))):
            raise ValueError("Invalid input variant checkpoint policy")
        # Do not reassess and switch representations after an input was chosen.
        context.record_input_variant(frozen)
        selected_call = replace(invocation, user_prompt=frozen["user_prompt"])
        from .variant_trace import trace_invocation
        trace_invocation('decision', selected_call, context)
        return selected_call
    if invocation.recovery_checkpoint.get("turn_id") or invocation.recovery_checkpoint.get("resumable"):
        raise ValueError("Running execution has no frozen input variant")
    policy = assess_local_file_read(invocation).to_payload()
    selected = ("path" if request.service_type == "agent_session"
                and policy["status"] == "available" and policy["scope"] == "policy" else "full")
    # Preserve injections and Harness/context wrappers. Never guess a lossy
    # transformation's boundary or silently discard authorization context.
    if invocation.user_prompt.count(request.prompt) != 1:
        raise ValueError("Input variant lost its canonical prompt boundary")
    prompt = (invocation.user_prompt.replace(request.prompt, spec["path_prompt"], 1)
              if selected == "path" else invocation.user_prompt)
    decision = {
        "version": 1, "execution_id": request.execution_id,
        "input_fingerprint": fingerprint, "selected": selected, "policy": policy,
        "user_prompt": prompt, "user_prompt_sha256": _sha(prompt),
    }
    # Synchronous durable checkpoint MUST finish before a model can receive it.
    context.record_input_variant(decision)
    selected_call = replace(invocation, user_prompt=prompt)
    from .variant_trace import trace_invocation
    trace_invocation('decision', selected_call, context)
    return selected_call


def input_variant_result(invocation, context, result):
    if invocation.request.metadata.get("input_variants") is None:
        return replace(result, output={**result.output, 'input_variant': {
            'selected': 'full', 'reason': 'input_variants_missing',
            'prompt_chars': len(invocation.user_prompt), 'contains_snapshot_path': False}})
    decision = context.current_input_variant()
    summary = {key: decision[key] for key in (
        "execution_id", "input_fingerprint", "selected", "policy", "user_prompt_sha256",
    )}
    if "version" in decision:
        summary["version"] = decision["version"]
    from .variant_trace import trace_invocation
    row = trace_invocation('result', invocation, context)
    summary.update({key: row[key] for key in ('business_ref', 'role', 'reason', 'prompt_chars', 'contains_snapshot_path')})
    # A selection receipt is not a native Read receipt.
    return replace(result, output={**result.output, "input_variant": summary})
