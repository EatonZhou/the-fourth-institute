"""Classify a native terminal failure for the Resident execution engine."""

from __future__ import annotations

from ..backend_contracts import BackendContext, BackendInvocation
from ..contracts import ExecutionControlSignal
from .egress import egress_state, location_restricted, route_upstream
from .failures import is_egress_block_failure, is_network_failure, is_usage_limit_failure


# A Provider error with one of these in its text will fail again the same way.
_UNCONTINUABLE_ERROR_MARKERS = (
    "authenticat", "unauthorized", "api key", "api_key", "forbidden", "permission denied",
    "safety", "content policy", "policy violation", "insufficient", "balance", "billing", "credit",
    "context length", "context window", "prompt is too long", "maximum context", "too many tokens",
)
PROVIDER_CONTINUATION_WAIT_SECONDS = 540.0
# Limits used by the Resident before submitting another execution.
EGRESS_BLOCK_WAIT_SECONDS = 1800.0
EGRESS_PROBE_INTERVAL_SECONDS = 10.0
EGRESS_BLOCK_CONTINUE_ATTEMPTS = 5

# What continues a turn that is no longer running (its Provider process
# restarted, or a Worker left it): the Provider gets no input twice.
INTERRUPTED_TURN_CONTINUATION = "continue"


def report_recovery_input(
    context: BackendContext,
    *,
    provider: str,
    reason: str,
    prompt: str,
    input_delivery: str,
    turn_id: str,
    image_count: int = 0,
) -> None:
    """Record the input Portal hands a Provider to recover a turn, as it goes out.

    ``reason``: ``worker_handover`` (a handover interrupted a Codex turn),
    ``turn_interrupted`` (the Provider's process no longer ran the turn),
    ``provider_error`` or ``provider_transition``.  ``input_delivery``:
    ``continued`` (the Provider had the turn's input) or ``first_delivery``
    (it never had it; ``prompt`` is the turn's own input).  A Worker that
    attaches to a running turn sends nothing and records nothing here.
    """

    context.emit("recovery_input_sent", {
        "provider": provider, "reason": reason, "prompt": prompt,
        "input_delivery": input_delivery, "turn_id": turn_id,
        **({"image_count": image_count} if image_count else {}),
    })


def raise_provider_turn_failure(
    error: Exception, *, invocation: BackendInvocation, context: BackendContext, provider_id: str, turn_started: bool,
) -> None:
    """Report a recoverable terminal failure and leave retry scheduling to the execution engine."""
    from ..turn_continuation import ProviderTurnEnded

    constraints = getattr(getattr(invocation, 'request', None), 'runtime_options', {}).get('execution_constraints')
    if isinstance(constraints, dict) and constraints.get('text_only') is True:
        # A constrained business turn cannot silently become a second model request.
        raise error
    if str(getattr(error, 'error_code', '') or '') in {
        'provider_turn_deadline', 'provider_turn_cancel_pending', 'provider_observation_lost',
    }:
        # An explicit native deadline is an execution control boundary. A
        # recovery prompt would start work that the caller just bounded, or
        # duplicate effects of an accepted prompt whose outcome is unknown.
        raise error
    policy = getattr(invocation, "provider_error_recovery", None)
    text = str(error).casefold()
    session = getattr(invocation, "session", None)
    upstream = route_upstream(provider_id, str(getattr(session, "backend_route_id", "") or ""))
    restricted = location_restricted(upstream)
    egress = "blocked" if restricted and is_egress_block_failure(text) else ""
    if (
        not egress
        and restricted
        and policy is not None
        and turn_started
        and is_network_failure(text)
        and not context.is_cancelled()
        and egress_state(upstream) != "allowed"
    ):
        egress = "unreachable"
    if (policy is None or not turn_started or context.is_cancelled()
            or isinstance(error, (InterruptedError, ExecutionControlSignal, ValueError, TypeError))
            or is_usage_limit_failure(text)
            or (not egress and any(marker in text for marker in _UNCONTINUABLE_ERROR_MARKERS))):
        raise error
    raise ProviderTurnEnded(
        f"egress_{egress}" if egress else "provider_system_error",
        input_received=getattr(error, "input_received", turn_started),
        upstream=upstream, diagnostic=str(error)[:300],
    ) from error
