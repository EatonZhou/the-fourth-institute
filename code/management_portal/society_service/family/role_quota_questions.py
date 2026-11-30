"""Resolve answers to quota questions already delivered to a Family facade."""
from __future__ import annotations

import logging
from typing import Any, Mapping

from management_common.async_questions import answered_set
from management_common.message_identity import derived_message_identity

BUSINESS_REF = "family-role-quota"
CONTINUE = "用当前账号的 credits 继续"
WAIT = "等额度重置"
ADD_ACCOUNT = "我去补账号"


def question_of(facade_id: str, message: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The facade's own quota question this user message answers; None for any other message."""

    source_id = answered_set(message)
    if not source_id:
        return None
    from ..resident import conversation_stream as resident_conversation_stream
    repository = resident_conversation_stream.get_repository()
    if not repository.message_business_ref(facade_id, source_id).startswith(BUSINESS_REF + "/"):
        return None
    return repository.message(facade_id, source_id)


def choice_of(answer: Mapping[str, Any] | None) -> str:
    """The option an answer to the quota question chose."""

    return next((str(entry.get("answer") or "").strip()
                 for part in (answer or {}).get("content_parts") or [] if part.get("type") == "async_question_answer"
                 for entry in part.get("answers") or []), "")


def post_result(facade_id: str, answer_id: str, actor: str, text: str) -> None:
    """Say in the facade Conversation what the answer did."""

    from .. import outward_messages
    try:
        outward_messages.post_platform_notice(
            facade_id, [actor], text,
            message_id=derived_message_identity("family-role-quota-result", facade_id, answer_id),
            business_ref=f"{BUSINESS_REF}-result",
        )
    except (KeyError, PermissionError, ValueError):
        logging.getLogger(__name__).exception("Family role quota result was not posted on %s", facade_id)
