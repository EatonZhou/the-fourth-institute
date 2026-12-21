"""Reading a Resident Conversation's history: pages, replies, input history and search."""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

from management_common.async_questions import visible_message_input_ids
from management_common.principal.principal_core import message_attribution

from management_portal.execution.message_projection import chat_neighbors, chat_search_key, chat_text_matches

from .conversation_inputs import ConversationInputs
from .conversation_messages import ConversationMessages
from .conversation_records import DEFAULT_HISTORY_LIMIT, MAX_HISTORY_LIMIT, message_from_storage, required_resident_id
from ..state_store import LineageDataStore


MessageProjection = Mapping[str, Callable[[str, list[dict[str, Any]]], list[dict[str, Any]]]]


class ConversationHistory:
    """Read-only pages and searches of the messages of Resident Conversations."""

    def __init__(
        self,
        state_store: LineageDataStore,
        read_chat,
        messages: ConversationMessages,
        inputs: ConversationInputs,
    ) -> None:
        self.state_store = state_store
        self.read_chat = read_chat
        self.messages = messages
        self.inputs = inputs

    def recent_headers(
        self, resident_id: str, *, before_message_id: str = "",
    ) -> Iterator[dict[str, Any]]:
        """Newest first. A caller needing only a few turns can stop after those headers."""
        owner = required_resident_id(resident_id)
        before = before_message_id
        while True:
            rows = self.read_chat("read_chat_headers", owner, limit=DEFAULT_HISTORY_LIMIT, before_message_id=before)
            for row in reversed(rows):
                yield {**row, **message_attribution(row)}
            if len(rows) < DEFAULT_HISTORY_LIMIT:
                return
            anchor = rows[0]["message_id"]
            if not anchor or anchor == before:
                raise ValueError("Conversation history did not advance")
            before = anchor

    def read_messages(self, resident_id: object, *, limit: int = 0) -> list[dict[str, Any]]:
        return [
            message_from_storage(message)
            for message in self.read_chat("read_chat_messages",
                required_resident_id(resident_id),
                limit=limit,
            )
        ]

    def replies(
        self,
        resident_id: object,
        message_id: object,
        *,
        until_message_id: object = "",
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """The Agent messages answering an input, intermediate outputs included, oldest first."""

        return [
            message_from_storage(message)
            for message in self.read_chat("chat_replies",
                required_resident_id(resident_id),
                str(message_id or "").strip(),
                until_message_id=str(until_message_id or "").strip(),
                limit=limit,
            )
        ]

    def latest_message(
        self,
        resident_id: object,
        *,
        role: str = "",
    ) -> dict[str, Any] | None:
        stream_id = required_resident_id(resident_id)
        stored = self.read_chat("latest_chat_message", stream_id, role=role)
        if stored is not None and stored.get("grouped_into_message_id"):
            # A group's members come just before it: the group is the newest message.
            stored = self.read_chat("chat_message", stream_id, str(stored["grouped_into_message_id"])) or stored
        return message_from_storage(stored) if stored is not None else None

    def public_messages(
        self,
        resident_id: object,
        *,
        limit: int = 0,
    ) -> list[dict[str, Any]]:
        return self.read_messages(resident_id, limit=limit)

    def public_messages_many(
        self, resident_ids: Sequence[object], *, limit: int = 0, interactive_only: bool = False,
    ) -> dict[str, list[dict[str, Any]]]:
        """``public_messages`` of several Residents in one read."""
        ids = [required_resident_id(resident_id) for resident_id in resident_ids]
        return {stream_id: [message_from_storage(message) for message in stored]
                for stream_id, stored in self.read_chat("read_chat_messages_many", ids, limit=limit,
                                                      interactive_only=interactive_only).items()}

    def messages_before_input(self, resident_id: str, message_id: str, *, limit: int) -> list[dict]:
        """Bound history to a durable input identity and the current context reset."""
        return [message_from_storage(message) for message in self.read_chat("read_chat_messages_through_turn",
            required_resident_id(resident_id), [message_id], limit=limit, include_turn=False,
        )]

    def messages_through_turn(
        self,
        resident_id: object,
        message_ids: Sequence[object],
        *,
        limit: int,
    ) -> list[dict[str, Any]]:
        return [
            message_from_storage(message)
            for message in self.read_chat("read_chat_messages_through_turn",
                required_resident_id(resident_id),
                message_ids,
                limit=limit,
            )
        ]

    def messages_page(
        self,
        resident_id: object,
        page_token: object,
        *,
        limit: int = DEFAULT_HISTORY_LIMIT,
    ) -> dict[str, Any]:
        stream_id = required_resident_id(resident_id)
        safe_limit = max(1, min(int(limit or DEFAULT_HISTORY_LIMIT), MAX_HISTORY_LIMIT))
        try:
            before_ordinal = int(str(page_token or "").strip())
        except ValueError as exc:
            raise ValueError("Invalid Conversation page token") from exc
        if before_ordinal <= 0:
            raise ValueError("Invalid Conversation page token")
        page = self.read_chat("read_chat_message_page",
            stream_id,
            before_ordinal=before_ordinal,
            limit=safe_limit,
        )
        next_boundary = page.get("next_before_ordinal")
        messages = self.messages.tool_status_messages([message_from_storage(item) for item in page.get("messages") or []], resident_id=stream_id)
        with self.state_store.database.read() as connection:
            values = self.inputs.snapshot_input_values(connection, stream_id, visible_message_input_ids(messages))
        input_states = self.inputs.with_replies(stream_id, values)
        return {
            "resident_id": stream_id,
            "messages": messages,
            "input_states": input_states,
            "next_page_token": str(next_boundary) if next_boundary else "",
        }

    def input_history_page(
        self,
        resident_id: object,
        sender: object,
        page_token: object = "",
        *,
        limit: int = 50,
    ) -> dict[str, Any]:
        """What ``sender`` typed in the Resident's conversation, newest first, for the input history."""

        stream_id = required_resident_id(resident_id)
        safe_limit = max(1, min(int(limit or 50), MAX_HISTORY_LIMIT))
        token = str(page_token or "").strip()
        before_ordinal = None
        if token:
            try:
                before_ordinal = int(token)
            except ValueError as exc:
                raise ValueError("Invalid input page token") from exc
            if before_ordinal <= 0:
                raise ValueError("Invalid input page token")
        page = self.read_chat("read_input_history",
            stream_id, str(sender or ""), before_ordinal=before_ordinal, limit=safe_limit,
        )
        next_boundary = page.get("next_before_ordinal")
        return {
            "resident_id": stream_id,
            "messages": [message_from_storage(item) for item in page.get("messages") or []],
            "next_page_token": str(next_boundary) if next_boundary else "",
        }

    def search_messages(
        self,
        resident_ids: Sequence[object],
        query: object,
        *,
        page_token: object = "",
        limit: int = 50,
        project_messages: MessageProjection | None = None,
    ) -> dict[str, Any]:
        requested = [
            required_resident_id(item)
            for item in resident_ids
            if str(item or "").strip()
        ]
        needle = str(query or "").strip().casefold()
        if not needle:
            raise ValueError("Conversation search query required")
        safe_limit = max(1, min(int(limit or 50), 200))
        try:
            offset = int(str(page_token or "0").strip() or "0")
        except ValueError as exc:
            raise ValueError("Invalid Conversation search page token") from exc
        if offset < 0:
            raise ValueError("Invalid Conversation search page token")
        projections = project_messages or {}
        projected = [rid for rid in requested if rid in projections]
        ordinary = [rid for rid in requested if rid not in projections]
        # Family visibility can suppress, restore or insert messages. Search
        # this final view, including neighbors, never the raw facade trace.
        matches = []
        for start in range(0, len(projected), 50):
            batch = projected[start:start + 50]
            histories = self.public_messages_many(batch)
            for rid in batch:
                messages = projections[rid](rid, histories[rid])
                for index, message in enumerate(messages):
                    if chat_text_matches(message["content_parts"], needle, role=message.get("role")):
                        matches.append({"resident_id": rid, "message": message, **chat_neighbors(messages, index)})

        # At most len(matches) projected hits can displace ordinary hits.
        # Skip the guaranteed prefix at the owner, even on a mixed deep page.
        skip = max(0, offset - len(matches)) if ordinary else 0
        start = offset - skip
        more = False
        if ordinary:
            page = self.read_chat("search_chat_messages", ordinary, needle, offset=skip, limit=start + safe_limit)
            more = page["has_more"]
            for hit in page["results"]:
                matches.append({**hit, "message": message_from_storage(hit["message"])})
        if projected:
            order = {rid: i for i, rid in enumerate(requested)}
            matches.sort(key=lambda hit: (*chat_search_key(hit["message"]), -order[hit["resident_id"]]), reverse=True)
        selected = matches[start:start + safe_limit]
        return {
            "query": str(query or "").strip(),
            "results": selected,
            "next_page_token": str(offset + len(selected)) if more or start + safe_limit < len(matches) else "",
        }
