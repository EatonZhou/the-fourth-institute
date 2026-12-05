"""Accept Telegram chunks atomically with their conversation cursor."""
from urllib.error import HTTPError
from uuid import uuid4

from management_common.tasks.attempts import current_attempt
from management_portal.resources import business_tasks, business_tasks_runtime
from . import outbound_tasks as outbound
from .telegram_format import split_telegram_text

KIND = outbound.TELEGRAM


def collect(router, state, *, force=False):
    store = router.store
    query = "SELECT *, xmin::text AS version FROM chat_state WHERE chat_id=? AND channel='telegram'"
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


def deliver(task_id, payload):
    from .cli import router_core
    from .telegram_adapter import TelegramAdapter
    from .telegram_client import TelegramClient
    router = router_core()
    job = current_attempt()
    if job:
        return _send(TelegramAdapter(router, client=TelegramClient()), job)


def send_pending(adapter, task_id):
    return business_tasks_runtime.advance(KIND, task_id)


def _invalid(conn, job):
    payload = job['payload']
    found = conn.execute(
        "SELECT 1 FROM chat_state AS chat JOIN telegram_contacts AS contacts USING (telegram_user_id) "
        "WHERE chat.chat_id=? AND chat.channel='telegram' AND chat.telegram_user_id=? "
        "AND chat.portal_actor=? AND lower(contacts.portal_actor)=lower(chat.portal_actor) FOR SHARE OF chat, contacts",
        (payload['chat_id'], payload['telegram_user_id'], job['actor'])).fetchone()
    return not found


def _send(adapter, job):
    router = adapter.router
    with router.store.transaction() as conn:
        if _invalid(conn, job):
            outbound.transition(conn, job, state="failed", error="binding_changed")
            return
        if job['progress'].get('dispatch_started'):
            # Telegram has no client idempotency key or query for a lost receipt.
            outbound.transition(conn, job, state="failed", error="Telegram send receipt unavailable")
            return
    payload = job['payload']
    item = outbound.restore_item(router, job['actor'], payload['item'], payload['chat_id'])
    text = split_telegram_text(item['text'])[item['piece']] if item.get('source_reply') or 'question_step' in item else item['text']
    with router.store.transaction() as conn:
        if _invalid(conn, job):
            outbound.transition(conn, job, state="failed", error="binding_changed")
            return
        marked = conn.execute(f"""UPDATE {outbound.table()} SET progress=jsonb_set(progress,'{{dispatch_started}}','true'),
                    updated_at=clock_timestamp() WHERE kind=? AND task_id=? AND lease_owner=? AND attempts=?
                    AND lease_until>clock_timestamp() AND cancel_requested_at IS NULL
                    AND NOT progress @> '{{"dispatch_started":true}}'""",
                              (KIND, job['task_id'], job['lease_owner'], job['attempts'])).rowcount
        if not marked:
            return 1
    chat = payload['chat_id']
    try:
        result = adapter._send_chunk(chat_id=chat, text=text, reply_markup=item.get("reply_markup") if item.get("last", True) else None,
                                     reply_to_message_id=item.get("reply_to_telegram_message_id") or 0)
        message_id = int(result['result']['message_id'])
    except Exception as exc:
        # Retry only a definite refusal. The server might have accepted a send
        # whose response was lost. Reporting that uncertainty prevents a duplicate.
        cause = exc.__cause__
        with router.store.transaction() as conn:
            if isinstance(cause, HTTPError) and 400 <= cause.code < 500:
                outbound.transition(conn, job, state="queued", delay=30, error=f"Telegram HTTP {cause.code}",
                                    progress={"dispatch_started": False})
            else:
                outbound.transition(conn, job, state="failed", error="Telegram send receipt unavailable")
        return
    with router.store.transaction() as conn:
        if _invalid(conn, job):
            outbound.transition(conn, job, state="failed", error="binding_changed", result={"message_id": message_id})
            return
        link = item.get('link')
        if link:
            router.store.link_message(chat, message_id, link['resident_id'], link['message_id'], excerpt=text)
        if item.get('question_session') and item.get('last', True):
            router.store.update_question_session(item['question_session'], telegram_message_id=message_id)
        router.waiting.replied(chat)
        outbound.transition(conn, job, state="succeeded", result={"message_id": message_id})


def expire(task_id, payload, reason):
    # Only the task owns lifecycle. There is no domain outbox to mark.
    pass


def register_handlers():
    from . import weixin_adapter
    business_tasks.register(KIND, deliver, expire)
    business_tasks.register(outbound.WEIXIN, weixin_adapter.deliver, weixin_adapter.expire)
