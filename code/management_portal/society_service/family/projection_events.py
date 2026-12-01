"""Projection events for Family facades."""
from __future__ import annotations

from typing import Any, Mapping

from management_common.async_questions import answered_set

from ..input_progress import event_input_ids
from ..resident import conversation_stream as resident_conversation_stream
from ..resident import mailbox as resident_mailbox
from . import activity as family_activity
from . import question_projection
from .relay_ledger import relay_sources_of
from .relay_marks import parse_relay_mark


def changed_roster_facades(before: Mapping[str, Any] | None, after: Mapping[str, Any]) -> list[str]:
    """Chat snapshots subscribe to facade projections, not Lineage graph changes."""
    def rosters(lineage: Mapping[str, Any]) -> dict[str, tuple]:
        result = {}
        for block in lineage.get("function_blocks") or []:
            family = block.get("family") or {}
            facade = family.get("facade")
            if facade:
                result[facade] = (block["id"], family.get("title"), family.get("router"),
                                  family.get("steward"), tuple(sorted(family.get("members") or [])))
        return result

    old, new = rosters(before or {}), rosters(after)
    return sorted(facade for facade in old.keys() | new.keys() if old.get(facade) != new.get(facade))


def projection_targets(event: Mapping[str, Any]) -> list[str]:
    """The facades whose projected Conversation changes with this member Conversation event."""

    resident_id = str(event.get("resident_id") or "")
    if not resident_id:
        return []

    message_ids = event_input_ids(event)
    expanded = list(dict.fromkeys([
        *message_ids,
        *(member for message_id in message_ids
          for member in resident_mailbox.members_of({"resident_id": resident_id}, message_id)),
    ]))
    targets = []
    visited = set()
    for message_id in expanded:
        while message_id and message_id not in visited:
            visited.add(message_id)
            if _carries_relay_mark(resident_id, message_id):
                targets.extend(facade_id for facade_id, _ in relay_sources_of(resident_id, message_id))
                break
            message_id = _UNMARKED.get((resident_id, message_id))
    return list(dict.fromkeys([*targets, *family_activity.projection_targets(event)]))


_UNMARKED: dict[tuple[str, str], str] = {}


_UNMARKED_LIMIT = 4096


def _carries_relay_mark(resident_id: str, message_id: str) -> bool:
    # business_ref never changes once a message is stored, so a message without
    # a relay mark is remembered and not read again.
    key = (resident_id, message_id)
    if key in _UNMARKED:
        return False
    repository = resident_conversation_stream.get_repository()
    if parse_relay_mark(repository.message_business_ref(resident_id, message_id)) is not None:
        return True
    message = repository.message(resident_id, message_id)
    if message is not None:
        parent = ""
        if source := answered_set(message):
            question = repository.message(resident_id, source)
            parent = question_projection.reply_input(question)
            if not parent or not question_projection.direct_answer(resident_id, message, question, repository.message(resident_id, parent)):
                return False
        if len(_UNMARKED) >= _UNMARKED_LIMIT:
            _UNMARKED.pop(next(iter(_UNMARKED)))
        _UNMARKED[key] = parent
    return False
