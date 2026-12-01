"""Question ownership and continuation replies in a Family conversation."""
from management_common.async_questions import answered_set, question_answer_id, question_set

MAX_PROJECTED_REPLIES = 20


def reply_input(reply):
    reply = reply or {}
    return str((reply.get("conversation_context") or {}).get("request_message_id")
               or reply.get("display_reply_to_message_id") or reply.get("reply_to_message_id") or "")


def direct_answer(owner, answer, question, request):
    """A direct continuation belongs to the same sender and the exact question's answer slot."""
    card = question_set(question)
    return bool(card and answer and request and request.get("role") == "user"
                and answer.get("role") == "user" and not answer.get("business_ref")
                and answer.get("author_id") and answer["author_id"] == request.get("author_id")
                and answer.get("message_id") == card.get("answer_message_id") == question_answer_id(owner, question["message_id"])
                and answered_set(answer) == question["message_id"])


def include_replies(rounds, repository):
    # A direct answer has its own display block on the worker. Only its
    # verified question edge can extend a projected request into that block.
    pending = [(key, reply) for key, value in rounds.items() for reply in value["replies"]
               if question_set(reply)]
    visited = set()
    while pending:
        candidates = []
        for key, question in pending:
            slot = (key[0], question_set(question)["answer_message_id"])
            if (key, slot) not in visited:
                visited.add((key, slot))
                candidates.append((key, question, slot, (key[0], reply_input(question))))
        if not candidates:
            break
        stored = repository.messages.stored_messages_many(
            list(dict.fromkeys(identity for _, _, slot, parent in candidates for identity in (slot, parent))))
        verified = [(key, slot) for key, question, slot, parent in candidates
                    if direct_answer(key[0], stored.get(slot), question, stored.get(parent))]
        blocks = repository.reply_blocks(list(dict.fromkeys(slot for _, slot in verified)),
                                         limit=MAX_PROJECTED_REPLIES) if verified else {}
        pending = []
        for key, slot in verified:
            replies = rounds[key]["replies"]
            seen = {reply["message_id"] for reply in replies}
            for reply in blocks[slot]["replies"]:
                if reply["message_id"] not in seen:
                    replies.append(reply)
                    seen.add(reply["message_id"])
                    if question_set(reply):
                        pending.append((key, reply))
            # The existing facade page keeps the latest replies in trace order.
            if len(replies) > MAX_PROJECTED_REPLIES:
                replies.sort(key=lambda item: (item.get("conversation_position") or {}).get("ordinal", 0))
                del replies[:-MAX_PROJECTED_REPLIES]
