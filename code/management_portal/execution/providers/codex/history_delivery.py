"""Deliver a frozen PostgreSQL window, with a durable per-thread import receipt.

The caller owns the provider thread execution lock. An unacknowledged import
is ambiguous: the append-only provider operation must not be retried blindly.
"""
from __future__ import annotations

from management_common.canonical_json import canonical_json_digest
import hashlib
from typing import Any, Callable, Mapping, Sequence

from ...agent_data.data_store import AgentDataStore, get_agent_data_store, stable_segment_id
from .history import response_items_from_segments
from ...harness.history import approximate_value_tokens


def effective_segments(segments):
    start = next((i for i in reversed(range(len(segments))) if segments[i].get("segment_type") == "compaction"), 0)
    return segments[start:]


def _prefix(segments, budget):
    """Choose a whole-segment prefix, keeping tool requests with their results."""
    length = 0
    boundaries = []
    calls = set()
    for index, segment in enumerate(segments, 1):
        items = response_items_from_segments([segment])
        length += approximate_value_tokens(items)
        for item in items:
            if item["type"] in {"function_call", "custom_tool_call"}:
                calls.add(item["call_id"])
            elif item["type"] in {"function_call_output", "custom_tool_call_output"}:
                calls.discard(item["call_id"])
        if not calls:
            boundaries.append((index, length))
    if not boundaries:
        raise ValueError("Cannot compact an incomplete tool exchange")
    # Reserve half the usable window for the native checkpoint and estimation
    # error. Never send a multi-window suffix back through a new execution.
    if length > budget:
        for end, cost in boundaries:
            if end == 1 and segments[0]["segment_type"] == "compaction":
                continue
            if length - cost <= budget // 2:
                return segments[:end]
        raise ValueError("Cannot compact an incomplete tool exchange")
    return segments[:boundaries[-1][0]]


class CodexHistoryDelivery:
    def __init__(
        self, *, references: Sequence[Mapping[str, Any]], route_id: str,
        agent_id: str, actor: str, execution_id: str,
        send: Callable[[str, list[dict[str, Any]]], None],
        store: AgentDataStore | None = None,
        context_window_tokens: int = 0, automatic: bool = False, input_tokens: int = 0,
    ) -> None:
        self.automatic = automatic
        self.input_tokens = input_tokens
        self.store = store or get_agent_data_store()
        self.references = list(references)
        self.remaining_references = list(references)
        self.route_id = route_id
        self.agent_id = agent_id
        self.actor = actor
        self.execution_id = execution_id
        self.send = send
        self.context_window_tokens = context_window_tokens

    def _read(self, identity: str) -> dict[str, Any] | None:
        try:
            return self.store.operation_record(identity)
        except KeyError:
            return None

    def initialize(self, thread_id: str) -> None:
        if not self.references:
            return
        # The first batch uses the original per-thread receipt key. Following
        # batches have consecutive slots under the same thread execution lock.
        key = hashlib.sha256(f"codex\0{self.route_id}\0{thread_id}".encode()).hexdigest()[:32]
        delivered = []
        batch = 0
        while True:
            slot = key if batch == 0 else f"{key}_{batch}"
            intent_id = f"segment_fork_import_{slot}"
            receipt_id = f"segment_fork_import_ack_{slot}"
            receipt = self._read(receipt_id)
            if receipt is None:
                break
            content = receipt["content"]
            delivered.extend(content["segments"])
            if content.get("checkpoint_segment_id"):
                delivered.append({"segment_id": content["checkpoint_segment_id"]})
            batch += 1
        intent = self._read(intent_id)
        if intent and intent["content"].get("state") == "resolution_required":
            raise RuntimeError(f"Codex history import requires owner review: {intent_id}")
        if intent is not None:
            raise RuntimeError(
                "Codex Fork history import outcome is unknown; refusing duplicate history injection"
            )
        positions = {ref["segment_id"]: index for index, ref in enumerate(delivered)}
        pending = []
        previous = -1
        for ref in self.references:
            position = positions.get(ref["segment_id"])
            if position is None:
                pending.append(ref)
            elif pending or position <= previous:
                raise ValueError("Codex history cannot be appended in the requested order")
            else:
                previous = position
        if not pending:
            return
        segments = self.store.fork_context_segments(pending)
        segments = effective_segments(segments)
        start = len(pending) - len(segments)
        items = response_items_from_segments(segments)
        if not items:
            return  # No provider append or acknowledgement is needed for display-only history.
        digest = canonical_json_digest(items)
        evidence = {
            "provider": "codex", "backend_route_id": self.route_id,
            "backend_session_id": thread_id, "history_sha256": digest,
            "segments": pending, "estimated_tokens": approximate_value_tokens(items),
            "window_start_segment_id": pending[start]["segment_id"],
        }

        def record(identity: str, state: str) -> None:
            self.store.put_operation_record(
                segment_id=identity, segment_type="harness",
                content={**evidence, "state": state}, content_type="application/json",
                metadata={"kind": "fork_history_delivery", "source": "execution"},
                created_by_actor_ref=self.actor, created_by_agent_id=self.agent_id,
                execution_id=self.execution_id,
            )

        record(intent_id, "requested")
        self.send(thread_id, items)
        record(receipt_id, "acknowledged")

    def source_model(self):
        ids = [ref["segment_id"] for ref in self.references]
        return self.store.contexts.source_model(ids)

    def compact_prefix(self, window_tokens, compact, *, attempt_id):
        """After a confirmed overflow, replace one prefix of the frozen source window."""
        if not attempt_id or window_tokens <= 0:
            raise ValueError("Missing native overflow identity or model window")
        refs = self.references
        key = stable_segment_id("codex-prefix", self.execution_id, canonical_json_digest(refs))
        generation = 0
        while True:
            identity = f"{key}_{generation}"
            receipt = self._read(identity)
            if not receipt:
                break
            entry = receipt["content"]
            refs = entry["remaining"]
            if entry["attempt_id"] == attempt_id:
                self.remaining_references = refs
                return response_items_from_segments(self.store.fork_context_segments(refs))
            generation += 1
        segments = effective_segments(self.store.fork_context_segments(refs))
        if not segments or len(segments) == 1 and segments[0]["segment_type"] == "compaction":
            raise ValueError("Codex overflow recovery cannot advance with only the latest checkpoint")
        prefix = _prefix(segments, max(1, window_tokens * 9 // 10 - self.input_tokens))
        if len(prefix) == 1 and prefix[0]["segment_type"] == "compaction":
            raise ValueError("Codex overflow recovery cannot advance beyond the latest checkpoint")
        items = response_items_from_segments(prefix)
        replacement = compact(items)
        if not replacement or not any(item.get("type") == "compaction" for item in replacement):
            raise ValueError("Native compaction did not return a checkpoint")
        if replacement == items:
            raise ValueError("Native compaction returned the rejected prefix unchanged")
        checkpoint = stable_segment_id("codex-prefix-checkpoint", identity)
        tail_start = len(refs) - len(segments) + len(prefix)
        remaining = [{"segment_id": checkpoint}, *refs[tail_start:]]
        with self.store.database.transaction():
            self.store.contexts.insert_import_checkpoint(
                self.agent_id, source_ids=[s["segment_id"] for s in prefix], segment_id=checkpoint,
                items=replacement, serialize=response_items_from_segments, actor=self.actor,
                execution_id=self.execution_id)
            self.store.put_operation_record(segment_id=identity, segment_type="harness",
                content={"attempt_id": attempt_id, "remaining": remaining}, content_type="application/json",
                metadata={"kind": "codex_prefix_recovery"}, created_by_actor_ref=self.actor,
                created_by_agent_id=self.agent_id, execution_id=self.execution_id)
        self.remaining_references = remaining
        return response_items_from_segments(self.store.fork_context_segments(remaining))
