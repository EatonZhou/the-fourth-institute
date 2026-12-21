"""Quote replies: a user message may quote one message of the Conversation it goes to (decision_c524c775e0be).

The sender names only the quoted message.  The platform checks that the
message shows in the same Conversation - in a Family facade's Conversation a
member reply shown there and the facade's record of a message it sent out
count too - and that the sender can read it, then fills in the quoted
message's author, opening text and attachment descriptions. The quote never changes after
that.  The Resident that receives the message reads the author and the
excerpt before the message's own text.
"""
from __future__ import annotations

from typing import Any, Mapping

from management_common.principal.principal_core import MAX_QUOTE_TEXT, message_quote
from management_portal.execution.message_projection import quote_block, readable_chat_parts

from .family import facade as family_facade; from .resident import access as resident_access, conversation_stream as resident_conversation_stream


def quote_text(message: Mapping[str, Any]) -> str:
    """A bounded excerpt, reserving room for image/file names even beside long text.

    Attachment descriptions are a snapshot, not copied media or access grants.
    The quote's message ID remains the way to open the original content.
    """

    parts = [part for part in message.get("content_parts") or [] if isinstance(part, Mapping)]
    text = "\n".join(
        str(part.get("text") or "")
        for part in readable_chat_parts(parts, message.get("role")) if part.get("type") == "text"
    ).strip()
    if not text:
        # A question card can be the entire message. Family routing and
        # revised answers still need a quote anchored to the original card.
        from management_common.async_questions import question_set
        card = question_set(message)
        if card:
            text = "\n".join(str(q.get("title") or "") for q in card.get("questions") or []
                             if isinstance(q, Mapping)).strip()
    attachments = "\n".join(
        f"[{({'image': '图片', 'file': '文件'})[part['type']]}] {str(part.get('name') or '').strip()}".rstrip()
        for part in parts if part.get("type") in ("image", "file")
    )[:MAX_QUOTE_TEXT // 2].rstrip()
    budget = MAX_QUOTE_TEXT - len(attachments) - (1 if attachments else 0)
    return "\n".join(filter(None, (text[:budget].rstrip(), attachments)))


def _shown(record: Mapping[str, Any], message_id: str) -> dict[str, Any] | None:
    """A message shown in a Resident's Conversation: one it holds, or on a facade a member reply shown there."""

    resident_id = str(record.get("resident_id") or "")
    found = resident_conversation_stream.get_repository().message(resident_id, message_id)
    if found is None and family_facade.is_facade(record):
        found = family_facade.projected_reply(record, message_id, current_member_only=True)
    return found


def quote_of(record: Mapping[str, Any], message_id: str) -> dict[str, str]:
    """Quote a shown message's text, question titles or attachments."""

    shown = _shown(record, message_id) if message_id else None
    text = quote_text(shown) if shown else ""
    if not text:
        return {}
    author = str(shown.get("author_id") or "").strip()
    if not author:
        author = str(record.get("resident_id") or "") if shown.get("role") == "agent" else "portal"
    return {"message_id": message_id, "author_id": author, "text": text}


def accept(
    record: Mapping[str, Any],
    requested: object,
    *,
    reader: str,
    message_id: str,
    relay_source: tuple[str, str] | None = None,
    reply_source_message_id: str = "",
) -> dict[str, str]:
    """The quote a delivered user message carries, checked and filled in; empty when it quotes nothing.

    A retry keeps the quote accepted the first time.  A Family Router's relay
    that names no quote carries the facade message's, pointed at the member's
    own Conversation where it has the quoted message. A Family reply carries
    its received source separately; it authorizes only the matching outward
    record, without opening the rest of the facade Conversation.
    """

    # An unquoted ordinary input has no quote identity to recover. Relay
    # retries still read their saved quote below before inheriting a source.
    if requested in (None, {}) and relay_source is None:
        return {}
    resident_id = str(record.get("resident_id") or "")
    existing = resident_conversation_stream.get_repository().message(resident_id, message_id) if message_id else None
    kept = message_quote(existing) if existing else {}
    if requested is None or requested == {}:
        return kept if existing else relay_quote(relay_source, resident_id)
    if not isinstance(requested, Mapping) or set(requested) != {"message_id"}:
        raise ValueError("quote 只给出被引用消息的 message_id，作者和摘录由平台填写")
    quoted_id = str(requested.get("message_id") or "").strip()
    if not quoted_id or quoted_id == message_id:
        raise ValueError("quote.message_id 需要指向这段对话中的另一条消息")
    if kept.get("message_id") == quoted_id:
        return kept
    from . import outward_messages

    received_reply = bool(reply_source_message_id) and outward_messages.reply_target(
        reader, reply_source_message_id,
    ) == (resident_id, quoted_id)
    if not received_reply and not resident_access.resident_visible_to_actor(dict(record), reader):
        raise PermissionError("发送者不能读取被引用的消息")
    quote = quote_of(record, quoted_id)
    if not quote:
        raise ValueError(f"被引用的消息不在这段对话中，或没有可引用的正文或附件：{quoted_id}")
    return quote


def with_quote(text: str, quote: Mapping[str, Any] | None) -> str:
    """A message as its Resident reads it: the quoted author and excerpt first, then the message itself."""

    if not quote:
        return text
    from .resident import record_domain as resident_record_domain

    author = str(quote.get("author_id") or "")
    title = str((resident_record_domain.find_resident_for_admission(author) or {}).get("title") or "") if author.startswith("resident_") else ""
    return f"{quote_block(quote, author_title=title)}\n\n{text}"


def relay_quote(source: tuple[str, str] | None, member_id: str) -> dict[str, str]:
    """The quote a relayed copy carries: the facade message's, pointed at the member's own Conversation.

    Where the member's Conversation has the quoted message - the member's own
    reply, or its copy of the request it took - the copy quotes that message;
    otherwise it keeps only the author and the excerpt.
    """

    from .resident import record_domain as resident_record_domain

    if source is None:
        return {}
    facade_id, facade_message_id = source
    stored = resident_conversation_stream.get_repository().message(facade_id, facade_message_id)
    quote = message_quote(stored) if stored else {}
    if not quote:
        return {}
    excerpt = {"author_id": quote["author_id"], "text": quote["text"]}
    quoted_id = quote.get("message_id", "")
    # Quotes need canonical identity/Family membership, never Workspace paths.
    facade, member = (resident_record_domain.find_resident_for_admission(rid)
                      for rid in (facade_id, member_id))
    if not quoted_id or not facade or not member:
        return excerpt
    link = family_facade.relay_links(facade, [quoted_id]).get(quoted_id) or {}
    if link.get("resident_id") == member_id and link.get("message_id"):
        quoted_id = str(link["message_id"])
    return quote_of(member, quoted_id) or excerpt
