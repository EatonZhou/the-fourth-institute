"""Channel transport projections of the Web owner's durable task rows."""
from __future__ import annotations

import hashlib

from management_common.tasks.schema import task_table as table
from management_common.portal.database import _database_schema
from management_common.tasks import store as tasks
from management_common.tasks.schema import SCANNER_WAKE

from .router_store import redact_sensitive

TELEGRAM = "telepus-telegram-reply"
WEIXIN = "telepus-weixin-send"
OPEN = "('queued','running','expiring')"


def delivery_prefix(chat, message_id):
    return hashlib.sha256((chat + "\0" + message_id).encode()).hexdigest() + "."


def delivery_generation(store, chat, message_id):
    """Under the collection transaction, serialize acceptance for one reply."""
    kind = WEIXIN if chat.startswith("weixin:") else TELEGRAM
    prefix = delivery_prefix(chat, message_id)
    with store.connect() as c:
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended(?,0))", (kind + prefix,))
        rows = c.execute(f"SELECT progress,payload FROM {table()} WHERE kind=? AND order_key=? AND jsonb_exists(payload->'item','generation') AND payload->'item'->>'delivery'=?",
                         (kind, chat, message_id)).fetchall()
    if any(not row['progress'].get('delivery_released') for row in rows):
        return None
    return max((int(row['payload']['item'].get('generation', 0)) for row in rows), default=-1) + 1


def delivery_id(chat, item, piece):
    part = "question" if item.get("question_session") else "text"
    return f"{delivery_prefix(chat, item['delivery'])}{item['generation']}.{part}.{piece}"


def release_delivery(store, chat, item):
    kind = WEIXIN if chat.startswith("weixin:") else TELEGRAM
    prefix = delivery_prefix(chat, item["delivery"])
    with store.transaction() as c:
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended(?,0))", (kind + prefix,))
        rows = c.execute(f"""SELECT task_id FROM {table()} WHERE kind=? AND order_key=?
            AND payload->'item'->>'delivery'=? AND (payload->'item'->>'generation')::integer=?
            AND state IN ('failed','cancelled') ORDER BY task_id FOR UPDATE""",
            (kind, chat, item["delivery"], item["generation"])).fetchall()
        for row in rows:
            tasks.record(c.raw, kind, row["task_id"], merge={"progress": {"delivery_released": True}}, touch=False)


def wake_web(store):
    with store.connect() as c:
        c.execute(f"SELECT {tasks.schema()}.state_notify(?, ?, ?)",
                  (_database_schema("business_tasks"), SCANNER_WAKE.domain, "Web"))


def transport_item(item):
    """The conversation owns reply bodies. Local command results have no source message."""
    item = {k: v for k, v in item.items() if k != "watch_from"}
    if item.get("question_session") and "question_step" in item:
        item.pop("reply_markup", None)
        item.pop("text", None)
    if item.get("source_reply"):
        item.pop("text", None)
    return redact_sensitive(item)


def restore_item(router, actor, item, chat):
    if item.get("question_session") and "question_step" in item:
        session = router.store.question_session(item['question_session'], chat)
        if not session or session['status'] != 'open' or session['step'] != item['question_step']:
            raise ValueError("Question is no longer open at this step")
        return {**item, **router.presentation._question_prompt(router, session)}
    if not item.get("source_reply"):
        return dict(item)
    link = item["link"]
    message = router.portal.message(actor, link["resident_id"], link["message_id"])
    if message.get("message_id") != link["message_id"]:
        raise ValueError("Telepus reply identity changed")
    text = router.reply_text(message, item.get("proactive")) or "（附件）"
    return {**item, "text": redact_sensitive(text) + item.get("controls", "")}


def transition(c, job, *, state, error="", progress=None, result=None, delay=0):
    """Fence transport receipts with the exact claim used for this send."""
    changed = tasks.finish(c.raw, job, state=None if delay else state, error=error,
                           delay=delay or None, progress=progress, result_ref=result)
    if not changed:
        raise RuntimeError("Telepus delivery lease expired")
