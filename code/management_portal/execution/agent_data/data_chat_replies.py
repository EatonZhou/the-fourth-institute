"""The replies Chat shows for its inputs, and each Execution's final reply."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from itertools import groupby
from typing import Any

from .data_chat import KEY_POSITION_METADATA, SHOWN_KEY_POSITION, ChatReads, chat_floors
from .record_values import in_batches


class ChatReplies:
    """Reads of the replies to Chat inputs."""

    def __init__(self, database: Any, *, chat: ChatReads) -> None:
        self.database = database
        self.chat = chat

    def chat_final_replies_many(
        self, requests: Mapping[str, Sequence[str]],
    ) -> dict[str, dict[str, tuple[str, str]]]:
        """For each input: (the final Agent answer, the last reply of any kind).

        Agent messages and Portal notices (failure, stop, compaction, command
        receipts) name the input they answer in ``reply_to_message_id``.  A
        Mailbox group's members are answered by their group.  An input that
        nothing answers is left out. Provider phases do not end a Portal input:
        after continuation its last current reply is the answer. The last reply
        of any kind supplies failure/stop notices.
        """

        wanted = {
            str(agent_id): list(dict.fromkeys(str(item or "").strip() for item in message_ids if str(item or "").strip()))
            for agent_id, message_ids in requests.items()
        }
        wanted = {agent_id: ids for agent_id, ids in wanted.items() if ids}
        if not wanted:
            return {}
        traces = self.chat.chat_traces(list(wanted))
        with self.database.read() as connection:
            return self.final_replies_in(connection, traces, wanted)

    @staticmethod
    def final_replies_in(connection, traces, wanted):
        """Resolve a batch on the caller's current trace projection."""
        owners = {trace: agent for agent, trace in traces.items()}
        pairs = [(trace, mid) for agent, trace in traces.items() for mid in wanted[agent]]
        replies = {}
        for chunk in in_batches(pairs):
            rows = connection.execute("""
                WITH requested AS MATERIALIZED (
                    SELECT trace,sequence_key_of(trace) AS sequence_key,input
                    FROM unnest(%s::text[],%s::text[]) q(trace,input)
                ), groups AS (
                    SELECT DISTINCT ON (q.sequence_key,q.input) q.sequence_key,q.input,position.message_id
                    FROM requested q JOIN chat_transform_sources src ON src.message_id=q.input
                    JOIN segments target ON target.segment_key=src.target_segment_key
                    JOIN chat_message_positions position ON position.source_key=position_key(target.segment_id)
                    AND position.source_kind='segment' AND position.sequence_key=q.sequence_key
                    WHERE position.message_id IS NOT NULL AND """ + SHOWN_KEY_POSITION + """
                    ORDER BY q.sequence_key,q.input,position.ordinal DESC,position.source_key DESC
                )
                SELECT q.trace,q.input,choice.priority,reply.* FROM requested q
                LEFT JOIN groups g USING(sequence_key,input)
                CROSS JOIN LATERAL (VALUES (0,q.input),(1,g.message_id)) choice(priority,identity)
                CROSS JOIN (VALUES ('model'),('harness')) kind(segment_type)
                CROSS JOIN LATERAL (
                    SELECT position.ordinal,position.segment_type,position.message_id
                    FROM chat_message_positions position WHERE position.sequence_key=q.sequence_key
                    AND position.reply_to=choice.identity AND position.reply_to IS NOT NULL
                    AND position.segment_type=kind.segment_type AND position.reply_candidate
                    AND """ + SHOWN_KEY_POSITION + """
                    ORDER BY position.ordinal DESC LIMIT 1
                ) reply WHERE choice.identity IS NOT NULL
                ORDER BY q.trace,q.input,choice.priority,reply.ordinal DESC
                """, tuple(list(column) for column in zip(*chunk))).fetchall()
            for (trace, mid), matches in groupby(rows, key=lambda row: (row["trace"], row["input"])):
                first = next(matches)
                latest = str(first["message_id"])
                answer = latest if first["segment_type"] == "model" else next((
                    str(r["message_id"]) for r in matches
                    if r["priority"] == first["priority"] and r["segment_type"] == "model"), "")
                replies.setdefault(owners[trace], {})[mid] = (answer, latest)
        return replies

    def chat_replies(
        self,
        agent_id: str,
        message_id: str,
        *,
        until_message_id: str = "",
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """The shown Agent messages that reply to ``message_id``, oldest first: the last ``limit``.

        Replies come after the message they answer; ``until_message_id`` (its
        final reply) ends the search, so a finished turn reads only its own
        messages.  Without it the search runs to the end of the Conversation.
        """

        return self.chat_replies_many(
            {agent_id: {message_id: until_message_id}}, limit=limit, _include_resource_cards=True,
        ).get(agent_id, {}).get(message_id, [])

    def chat_replies_many(
        self, requests: Mapping[str, Mapping[str, str]], *, limit: int = 20,
        _display_blocks: bool = False, _include_resource_cards: bool = False,
    ) -> dict[str, dict[str, list[dict[str, Any]]]]:
        """Read bounded reply windows together; each input keeps its own limit and order.

        Requests map Agent and input identity to an optional final reply identity.
        Positions and payloads are read in batches, never one round trip per input.
        """
        wanted = {agent: dict(inputs) for agent, inputs in requests.items() if inputs}
        result = {agent: {message: [] for message in inputs} for agent, inputs in wanted.items()}
        if not wanted:
            return result
        traces = self.chat.chat_traces(list(wanted))
        with self.database.read() as connection:
            if not traces:
                return result
            floors = chat_floors(connection, traces.values())
            pairs = list(dict.fromkeys(
                (sequence, identity) for agent, sequence in traces.items() for mid, until in wanted[agent].items()
                for identity in (mid, until) if identity
            ))
            positions = {}
            for chunk in in_batches(pairs):
                rows = connection.execute(
                    "SELECT q.sequence_id, MAX(position.ordinal) AS ordinal, q.message_id "
                    "FROM unnest(%s::text[],%s::text[]) q(sequence_id,message_id) JOIN sequences s USING(sequence_id) "
                    "JOIN chat_message_positions position ON position.sequence_key=s.sequence_key "
                    "AND position.message_id=q.message_id "
                    f"WHERE {SHOWN_KEY_POSITION} GROUP BY q.sequence_id,q.message_id",
                    tuple(list(column) for column in zip(*chunk)),
                ).fetchall()
                for row in rows:
                    positions[row["sequence_id"], row["message_id"]] = int(row["ordinal"])
            windows = [
                (agent, message, sequence, max(positions[(sequence, message)], floors.get(sequence, 0)),
                 positions.get((sequence, until), 2147483647))
                for agent, sequence in traces.items() for message, until in wanted[agent].items()
                if (sequence, message) in positions
            ]
            if _display_blocks:
                from ..chat.reply_placement import reply_windows
                windows = reply_windows(connection, windows)
            else:
                windows = [(*window, window[1]) for window in windows]
            for chunk in in_batches(windows):
                context_predicate = "OR position.segment_type IN ('input','harness')" if _display_blocks else ""
                resource_card = (
                    f"OR (position.source_kind='notice' AND ({KEY_POSITION_METADATA})#>>'{{message,parts,0,type}}'='resource_changes')"
                    if _include_resource_cards else ""
                )
                # Each input's newest replies by chat_message_positions_reply_idx.
                rows = connection.execute(
                    f"""
                    SELECT requested.agent_id,requested.message_id,reply.*
                    FROM unnest(%s::text[],%s::text[],%s::text[],%s::bigint[],%s::bigint[],%s::text[])
                         requested(agent_id,message_id,sequence_id,after_ordinal,until_ordinal,reply_to)
                    JOIN sequences trace USING(sequence_id)
                    CROSS JOIN LATERAL (
                        SELECT position.ordinal,position_id(position.source_key) AS segment_id,
                               {KEY_POSITION_METADATA} AS metadata_json
                        FROM chat_message_positions position
                        WHERE position.sequence_key=trace.sequence_key AND ((position.reply_to=requested.reply_to
                          AND position.segment_type='model'
                          AND (position.reply_candidate {resource_card} OR EXISTS (
                              SELECT 1 FROM jsonb_array_elements(
                                  COALESCE(({KEY_POSITION_METADATA})#>'{{message,parts}}', '[]'::jsonb)
                              ) part WHERE part->>'type' IN ('tool_call','tool_result')
                                AND part->>'tool_name' IN ('request_user_input','request_approval','mcp_elicitation')
                          ))
                          AND position.reply_to IS NOT NULL) {context_predicate})
                          AND position.ordinal > requested.after_ordinal AND position.ordinal <= requested.until_ordinal
                          AND {SHOWN_KEY_POSITION}
                        ORDER BY position.ordinal DESC LIMIT %s
                    ) reply
                    ORDER BY requested.agent_id,requested.message_id,reply.ordinal
                    """,
                    (*[list(column) for column in zip(*chunk)], max(1, int(limit))),
                ).fetchall()
                unique = {row["segment_id"]: row for row in rows}
                messages = {message["segment_id"]: message for message in self.chat.messages_from_rows(list(unique.values()))}
                for row in rows:
                    message = messages[row["segment_id"]]
                    if message["role"] == "agent" or (_display_blocks and
                            message.get("conversation_context", {}).get("request_message_id") == row["message_id"]):
                        result[row["agent_id"]][row["message_id"]].append(dict(message))
        return result
