"""Queue Telegram chunks atomically with their conversation cursor."""
from uuid import uuid4

from . import outbound_tasks as outbound
from .telegram_format import split_telegram_text

KIND = outbound.TELEGRAM


def collect(router, state, *, force=False):
    store = router.store
    query = ("SELECT *, xmin::text AS version FROM chat_state WHERE chat_id=? AND channel='telegram' "
             "AND chat_type IN ('', 'private') AND chat_id NOT LIKE '-%'")
    chat = state["chat_id"]
    with store.connect() as conn:
        snapshot = conn.execute(query, (chat,)).fetchone()
    if not snapshot or (snapshot["telegram_user_id"], snapshot["portal_actor"]) != (
            state["telegram_user_id"], state["portal_actor"]):
        return []
    state = store._chat(snapshot, chat)
    observation = router.observe_chat(state, force=force)
    with store.transaction() as conn:
        row = conn.execute(query + " FOR UPDATE", (chat,)).fetchone()
        if not row or row["version"] != snapshot["version"]:
            return []
        items = router.apply_chat_observation(state, observation)
        batch = uuid4().hex
        task_ids = []
        for item in items:
            pieces = split_telegram_text(item["text"])
            for index, piece in enumerate(pieces):
                chunk = {"link": item.get("link"), "piece": index}
                if item.get("question_session") and "question_step" in item:
                    chunk.update(question_session=item["question_session"], question_step=item["question_step"],
                                 first=index == 0, last=index == len(pieces) - 1)
                elif item.get("source_reply"):
                    chunk.update(source_reply=True, proactive=item.get("proactive"))
                else:
                    chunk["text"] = piece
                if index == 0:
                    chunk["reply_to_telegram_message_id"] = item.get("reply_to_telegram_message_id")
                if index == len(pieces) - 1:
                    chunk.update(reply_markup=item.get("reply_markup"), question_session=item.get("question_session"))
                if item.get("delivery"):
                    chunk.update(delivery=item["delivery"], generation=item["generation"])
                    task_id = outbound.delivery_id(chat, item, index)
                    if task_id in task_ids:
                        continue
                else:
                    task_id = f"{batch}.{len(task_ids):06d}"
                payload = {"chat_id": chat, "telegram_user_id": row["telegram_user_id"],
                           "item": outbound.transport_item(chunk)}
                outbound.tasks.enqueue(conn.raw, kind=KIND, task_id=task_id, payload=payload,
                                       subject=(item.get("link") or {}).get("resident_id", ""), actor=row["portal_actor"])
                task_ids.append(task_id)
    router.record_chat_check(state, observation)
    return task_ids
