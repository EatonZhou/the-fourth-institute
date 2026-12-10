"""Deliver a frozen PostgreSQL window, with a durable per-thread import receipt.

The caller owns the provider thread execution lock. An unacknowledged import
is ambiguous: the append-only provider operation must not be retried blindly.
"""
from __future__ import annotations

from management_common.canonical_json import canonical_json_digest
import hashlib
from typing import Any, Callable, Mapping, Sequence

from ...agent_data_contract import CodexHistoryBudgetExceeded
from ...agent_data.data_store import AgentDataStore, get_agent_data_store, stable_segment_id
from .history import response_items_from_segments
from ...harness.history import approximate_value_tokens


def effective_segments(segments):
    start = next((i for i in reversed(range(len(segments))) if segments[i].get("segment_type") == "compaction"), 0)
    return segments[start:]


def fit_import(items, window, *, automatic=False, previous_tokens=0, input_tokens=0, compact=None):
    """Size the wire history before recording an irreversible append intent."""
    limit = window * 9 // 10 - input_tokens
    budget = limit - previous_tokens
    tokens = approximate_value_tokens(items)
    if not window or tokens <= budget:
        return items, tokens, ""
    if not automatic:
        raise CodexHistoryBudgetExceeded(previous_tokens + tokens, max(0, limit))
    from .overflow_compaction import archived_tool_outputs, project_append_edits
    items = archived_tool_outputs(items)
    tokens = approximate_value_tokens(items)
    if tokens <= budget:
        return items, tokens, "archived_tool_outputs"
    items = project_append_edits(items, include_replacements=True)
    tokens = approximate_value_tokens(items)
    if tokens <= budget:
        return items, tokens, "archived_outputs_and_edits_v2"
    if budget <= 0 or compact is None:
        raise RuntimeError("Codex has no capacity for automatic history compaction")
    items = compact(items, budget)
    tokens = approximate_value_tokens(items)
    if tokens > budget:
        raise RuntimeError("Native compaction did not fit the automatic import window")
    return items, tokens, "native_compaction"


class CodexHistoryDelivery:
    def __init__(
        self, *, references: Sequence[Mapping[str, Any]], route_id: str,
        agent_id: str, actor: str, execution_id: str,
        send: Callable[[str, list[dict[str, Any]]], None],
        store: AgentDataStore | None = None,
        context_window_tokens: int = 0, automatic: bool = False, input_tokens: int = 0, compact=None,
    ) -> None:
        self.automatic = automatic
        self.input_tokens = input_tokens
        self.compact = compact
        self.store = store or get_agent_data_store()
        self.references = list(references)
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
        previous_tokens = 0
        unmeasured = []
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
            if "estimated_tokens" in content:
                previous_tokens += content["estimated_tokens"]
            else:
                unmeasured.extend(content["segments"])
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
        if self.automatic:
            segments = effective_segments(segments)
        start = len(pending) - len(segments)
        items = response_items_from_segments(segments)
        if not items:
            return  # No provider append or acknowledgement is needed for display-only history.
        if unmeasured and self.context_window_tokens:
            previous_tokens += approximate_value_tokens(response_items_from_segments(
                self.store.fork_context_segments(unmeasured)))
        items, tokens, projection = fit_import(
            items, self.context_window_tokens, automatic=self.automatic,
            previous_tokens=previous_tokens, input_tokens=self.input_tokens,
            compact=self.compact,
        )
        digest = canonical_json_digest(items)
        evidence = {
            "provider": "codex", "backend_route_id": self.route_id,
            "backend_session_id": thread_id, "history_sha256": digest,
            "segments": pending, "estimated_tokens": tokens,
            "window_start_segment_id": pending[start]["segment_id"],
            **({"projection": projection} if projection else {}),
        }

        def record(identity: str, state: str) -> None:
            self.store.put_operation_record(
                segment_id=identity, segment_type="harness",
                content={**evidence, "state": state}, content_type="application/json",
                metadata={"kind": "fork_history_delivery", "source": "execution"},
                created_by_actor_ref=self.actor, created_by_agent_id=self.agent_id,
                execution_id=self.execution_id,
            )

        if projection == "native_compaction":
            checkpoint = stable_segment_id("codex-import-compaction", intent_id,
                                           canonical_json_digest(pending[start:]), digest)
            with self.store.database.transaction():
                offset = self.store.contexts.insert_import_checkpoint(
                    self.agent_id, source_ids=[ref["segment_id"] for ref in pending[start:]],
                    segment_id=checkpoint, items=items, serialize=response_items_from_segments,
                    actor=self.actor, execution_id=self.execution_id,
                )
                evidence.update(checkpoint_segment_id=checkpoint, checkpoint_item_offset=offset)
                record(intent_id, "requested")
        else:
            record(intent_id, "requested")
        self.send(thread_id, items)
        record(receipt_id, "acknowledged")
