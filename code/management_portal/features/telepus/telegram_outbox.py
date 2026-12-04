"""Telegram reply chunks and their durable send requests share the claim transaction."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from management_portal.resources import business_tasks
from .router_store import document, redact_sensitive
from .telegram_format import split_telegram_text

KIND = "telepus-telegram-reply"
DDL = """
CREATE TABLE IF NOT EXISTS telegram_reply_outbox (
    id text PRIMARY KEY,
    sequence bigint GENERATED ALWAYS AS IDENTITY,
    chat_id text NOT NULL,
    telegram_user_id text NOT NULL,
    portal_actor text NOT NULL,
    item jsonb NOT NULL,
    deadline_at timestamptz NOT NULL,
    failed_reason text
);
CREATE INDEX IF NOT EXISTS telegram_reply_pending ON telegram_reply_outbox(chat_id, sequence)
WHERE failed_reason IS NULL;
CREATE INDEX IF NOT EXISTS attachment_expiry ON attachment_deliveries(expires_at, token);
"""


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
        task_ids = []
        for item in items:
            pieces = split_telegram_text(item["text"])
            for index, piece in enumerate(pieces):
                chunk = {"text": piece, "link": item.get("link")}
                if index == 0:
                    chunk["reply_to_telegram_message_id"] = item.get("reply_to_telegram_message_id")
                if index == len(pieces) - 1:
                    chunk.update(reply_markup=item.get("reply_markup"), question_session=item.get("question_session"))
                task_id = uuid4().hex
                deadline = datetime.now(timezone.utc) + timedelta(days=1)
                conn.execute("INSERT INTO telegram_reply_outbox(id, chat_id, telegram_user_id, portal_actor, item, deadline_at) "
                             "VALUES(?,?,?,?,?,?)", (task_id, row["chat_id"], row["telegram_user_id"],
                                                   row["portal_actor"], document(redact_sensitive(chunk)), deadline))
                business_tasks.enqueue(conn.raw, kind=KIND, task_id=task_id, payload={},
                                       deadline_at=deadline)
                task_ids.append(task_id)
    router.record_chat_check(state, observation)
    return task_ids


def deliver(task_id, payload):
    from .cli import router_core
    from .telegram_adapter import TelegramAdapter
    from .telegram_client import TelegramClient
    return send_pending(TelegramAdapter(router_core()), task_id, TelegramClient)


def send_pending(adapter, task_id, client_factory=None):
    store = adapter.router.store
    store.init_schema()
    # This session lock spans HTTP, but its acquiring transaction has already
    # committed. PostgreSQL releases it on process/connection loss.
    with store.connect() as conn:
        with conn.raw.transaction():
            record = conn.execute("SELECT chat_id FROM telegram_reply_outbox WHERE id=?", (task_id,)).fetchone()
            if not record:
                return
            chat = record["chat_id"]
            key = f"telepus.telegram.send:{store.schema}:{chat}"
            if not conn.execute("SELECT pg_try_advisory_lock(hashtextextended(?, 0))", (key,)).fetchone()[0]:
                return 1
        try:
            return _send_locked(adapter, conn, task_id, chat, client_factory)
        finally:
            try:
                with conn.raw.transaction():
                    conn.execute("SELECT pg_advisory_unlock(hashtextextended(?, 0))", (key,))
            except BaseException:
                conn.raw.close()
                raise


def _pending(conn, task_id):
    row = conn.execute("SELECT * FROM telegram_reply_outbox WHERE id=? AND failed_reason IS NULL FOR UPDATE",
                       (task_id,)).fetchone()
    if not row:
        return None
    reason = None
    if row["deadline_at"] <= datetime.now(timezone.utc):
        reason = "deadline_exceeded"
    else:
        binding = conn.execute(
            "SELECT contacts.portal_actor FROM chat_state AS chat "
            "JOIN telegram_contacts AS contacts USING (telegram_user_id) "
            "WHERE chat.chat_id=? AND chat.channel='telegram' AND chat.telegram_user_id=? "
            "AND chat.portal_actor=? FOR SHARE OF chat, contacts",
            (row["chat_id"], row["telegram_user_id"], row["portal_actor"])).fetchone()
        if not binding or binding["portal_actor"].casefold() != row["portal_actor"].casefold():
            reason = "binding_changed"
    if reason:
        conn.execute("UPDATE telegram_reply_outbox SET failed_reason=? WHERE id=?", (reason, task_id))
        return None
    return row


def _send_locked(adapter, conn, task_id, chat, client_factory):
    router = adapter.router
    with router.store.transaction(connection=conn):
        row = _pending(conn, task_id)
        if not row:
            return
        earlier = conn.execute("SELECT 1 FROM telegram_reply_outbox WHERE chat_id=? AND sequence<? "
                               "AND failed_reason IS NULL LIMIT 1", (chat, row["sequence"])).fetchone()
        if earlier:
            return 1
    item = row["item"]
    if not adapter.client:
        adapter.client = client_factory()
    try:
        result = adapter._send_chunk(chat_id=chat, text=item["text"], reply_markup=item.get("reply_markup"),
                                     reply_to_message_id=item.get("reply_to_telegram_message_id") or 0)
    except Exception as exc:
        # HTTP exceptions can carry a bot URL. Only the failure class belongs in a task row.
        raise RuntimeError(f"Telegram reply delivery failed ({type(exc).__name__})") from None
    message_id = int(result["result"]["message_id"])
    with router.store.transaction(connection=conn):
        if not _pending(conn, task_id):
            return
        link = item.get("link")
        if link:
            router.store.link_message(chat, message_id, link["resident_id"], link["message_id"], excerpt=item["text"])
        if item.get("question_session"):
            router.store.update_question_session(item["question_session"], telegram_message_id=message_id)
        router.waiting.replied(chat)
        conn.execute("DELETE FROM telegram_reply_outbox WHERE id=?", (task_id,))


def expire(task_id, payload, reason):
    from .router_store import RouterStore
    with RouterStore().transaction() as conn:
        conn.execute("UPDATE telegram_reply_outbox SET failed_reason='deadline_exceeded' "
                     "WHERE id=? AND failed_reason IS NULL", (task_id,))


def register_handlers():
    business_tasks.register(KIND, deliver, expire)
