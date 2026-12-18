"""Operations and JSON shapes shared by the signed Society/Execution AgentData port."""
from __future__ import annotations

import hashlib
from typing import Any

from management_common.canonical_json import canonical_json_digest

# Chat lookups addressed by (Resident, message) use rows on the wire. JSON
# objects cannot carry composite keys, and message IDs can repeat across holders.
MESSAGE_PAIR_READS = frozenset({
    "trace_message_versions", "trace_message_ordinals", "trace_chat_messages_many",
    "group_source_messages_many",
})

CHAT_READS = MESSAGE_PAIR_READS | {
    "read_chat_messages", "chat_replies", "latest_chat_message", "chat_message", "chat_message_ordinal", "chat_message_position",
    "read_chat_messages_many", "search_chat_messages", "read_chat_headers", "read_chat_messages_through_turn", "read_chat_message_page",
    "read_input_history", "chat_actor_activity", "chat_actor_activity_page",
    "chat_activity_page_token", "chat_activity_page_boundary", "chat_conversation_summaries",
    "bring_chat_current", "chat_signatures", "chat_user_counts", "chat_final_replies_many",
    "displayed_chat_message_ids", "trace_chat_messages", "chat_message_headers",
    "input_work_states", "execution_input_work_states", "chat_reply_blocks_many",
    "chat_replies_many", "message_groups", "chat_message_ancestors", "operation_record",
    "segment", "has_segment", "group_source_message", "interactive_tool_facts",
    "message_agent_ids_many", "subagent_id", "trace_sequence_id", "agent", "read_sequence",
    "input_history_predecessor", "trace_length", "execution", "retained_history_page",
    "retained_tool_evidence", "latest_input_execution", "terminal_input_execution",
    "recent_input_executions", "undelivered_interrupted_outputs",
}

COMMANDS = frozenset({
    "append_conversation_message", "update_chat_message", "put_operation_record",
    "record_completion_details", "record_context_reset", "ensure_agent", "display_chat_message", "attach_execution_inputs",
})


def stable_segment_id(*parts: object) -> str:
    digest = hashlib.sha256(
        "\0".join(str(part or "") for part in parts).encode("utf-8")
    ).hexdigest()[:32]
    return f"segment_{digest}"


def chat_segment_id(agent_id: object, message_id: object) -> str:
    return stable_segment_id("chat", agent_id, message_id)


def finish_conversation_summary(summary: dict[str, Any]) -> dict[str, Any]:
    """Turn a summary's ``actor_requests`` into its request ids and conversation signature."""

    requests = sorted(tuple(item) for item in summary.pop("actor_requests", []) or [])
    summary["actor_request_ids"] = [message_id for _at, message_id in requests]
    summary["actor_last_user_message_at"] = requests[-1][0] if requests else ""
    signature_facts = [
        summary["user_message_count"], summary["last_user_actor"],
        summary["last_user_message_at"], summary["actor_last_user_message_at"],
        summary["actor_request_ids"],
    ]
    if summary["actor_addressed_message_id"]:
        signature_facts += [summary["actor_addressed_message_id"], summary["actor_addressed_at"]]
    summary["conversation_signature"] = (
        canonical_json_digest(signature_facts)
        if any(signature_facts) else ""
    )
    return summary


class CodexHistoryBudgetExceeded(ValueError):
    error_code = "history_import_budget"

    def __init__(self, estimated_tokens: int, available_tokens: int) -> None:
        self.error_details = {
            "provider": "codex", "estimated_tokens": estimated_tokens,
            "available_tokens": available_tokens, "retryable": False,
        }
        super().__init__(
            f"Codex history exceeds the import budget ({estimated_tokens:,} estimated tokens; "
            f"{available_tokens:,} available). Select a shorter history or start with a fresh context."
        )
