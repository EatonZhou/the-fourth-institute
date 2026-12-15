"""Send committed Telegram chunks and register bridge task handlers."""
from urllib.error import HTTPError
from typing import Any

from management_common.tasks.attempts import current_attempt
from management_common.tasks import runtime as task_runtime
from . import outbound_tasks as outbound
from .telegram_format import markdown_to_telegram_html, split_telegram_text
from .telegram_queue import KIND, collect as collect


def is_telegram_format_error(exc: RuntimeError) -> bool:
    text = str(exc).lower()
    return "can't parse" in text or "entity" in text or "parse_mode" in text


class TelegramSender:
    def __init__(self, router, client):
        self.router = router
        self.client = client

    def _send_chunk(self, *, chat_id: str, text: str, reply_to_message_id: int = 0,
                    reply_markup: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.client:
            raise RuntimeError("telegram client required")
        try:
            return self.client.send_message(chat_id=chat_id, text=markdown_to_telegram_html(text),
                                            reply_to_message_id=reply_to_message_id or None,
                                            reply_markup=reply_markup, parse_mode="HTML")
        except RuntimeError as exc:
            if not is_telegram_format_error(exc):
                raise
            return self.client.send_message(chat_id=chat_id, text=text,
                                            reply_to_message_id=reply_to_message_id or None, reply_markup=reply_markup)


def deliver(task_id, payload):
    from .router_core import RouterCore
    from .telegram_client import TelegramClient
    job = current_attempt()
    if job:
        return _send(TelegramSender(RouterCore(), TelegramClient()), job)


def send_pending(adapter, task_id):
    return task_runtime.advance(KIND, task_id)


def _invalid(conn, job):
    payload = job['payload']
    from .configuration import current_chat, permitted
    if not permitted('telegram') or not current_chat(payload['chat_id']):
        return True
    found = conn.execute(
        "SELECT 1 FROM chat_state AS chat JOIN telegram_contacts AS contacts USING (telegram_user_id) "
        "WHERE chat.chat_id=? AND chat.channel='telegram' AND chat.telegram_user_id=? "
        "AND chat.chat_type IN ('', 'private') AND chat.chat_id NOT LIKE '-%' "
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
        marked = outbound.tasks.record(conn.raw, KIND, job["task_id"], match=outbound.tasks.Match(attempt=job, uncancelled=True, unless_progress={"dispatch_started": True}),
                                       merge={"progress": {"dispatch_started": True}})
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
    from . import notification_retry, telegram_room, telegram_support, weixin_adapter
    task_runtime.register(outbound.ROOM, telegram_room.run, expire)
    task_runtime.register(telegram_support.KIND, telegram_support.run, expire)
    task_runtime.register(notification_retry.KIND, notification_retry.run, notification_retry.expire)
    task_runtime.register(KIND, deliver, expire)
    task_runtime.register(outbound.WEIXIN, weixin_adapter.deliver, weixin_adapter.expire)
