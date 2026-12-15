"""Public Telegram questions use the existing poller, never a private chat binding."""
import hashlib
import json
import re

from management_common.tasks.attempts import TaskFailure, TaskRetry, current_attempt

from . import group_support as support
from . import telegram_room
from . import outbound_tasks as outbound
from .portal_client import PortalClient, RESIDENT_ID_RE
from .router_store import RouterStore
from .runtime import setting
from .telegram_client import TelegramClient

KIND = outbound.TELEGRAM_SUPPORT


def policy(chat_id):
    config = setting("telegram_group_support")
    if (type(chat_id) is not int or chat_id >= 0 or not isinstance(config, dict)
            or not isinstance(config.get("group_ids"), list)
            or not any(type(i) is int and i == chat_id for i in config["group_ids"])):
        return None
    local = config.get("policies", {}).get(str(chat_id))
    if local is not None:
        config = {**config, "resident": "", "settings_revision": "", **local}
    if (not RESIDENT_ID_RE.fullmatch(str(config.get("bridge", "")))
            or not re.fullmatch(r"[a-zA-Z0-9_]{5,32}", str(config.get("username", "")))
            or type(config.get("bot_id")) is not int or config["bot_id"] <= 0):
        return None
    if (not RESIDENT_ID_RE.fullmatch(str(config.get("resident", "")))
            or config["bridge"] == config.get("resident") or not config.get("settings_revision")):
        if not config.get("chatrooms", {}).get(str(chat_id)):
            return None
        return dict(config, resident="", settings_revision="")
    return config


def mention(message, username):
    # Telegram entity offsets count UTF-16 units, including surrogate pairs.
    data = message["text"].encode("utf-16-le")
    for entity in message.get("entities") or ():
        if entity.get("type") != "mention":
            continue
        start = entity["offset"] * 2
        end = start + entity["length"] * 2
        if data[start:end].lower() == ("@" + username.lower()).encode("utf-16-le"):
            return (data[:start] + data[end:]).decode("utf-16-le").strip()
    return None


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:32]


def route_key(cfg, chat):
    base = digest(cfg["bot_id"], chat, cfg["resident"], cfg["bridge"], cfg["settings_revision"])
    return digest(base, cfg["binding_key"]) if cfg.get("binding_key") else base


def speaker_key(cfg, chat, user_id):
    # Stable across prompt edits, unlike the policy-pinned queue route.
    scope = digest(cfg["bot_id"], chat, cfg.get("speaker_resident", cfg["resident"]), cfg["bridge"], cfg.get("speaker_scope", ""))
    return digest(scope, user_id)


def previous(conn, conversation, parent):
    row = conn.execute(
        f"SELECT payload,result_ref FROM {outbound.table()} WHERE kind=? AND state='succeeded' "
        "AND created_at>now()-interval '15 minutes' AND payload->>'conversation'=? "
        "AND result_ref->>'message_id'=? ORDER BY created_at DESC LIMIT 1",
        (KIND, conversation, str(parent))).fetchone()
    if row and row["result_ref"].get("answer"):
        return {"question": row["payload"]["data"]["question"], "answer": row["result_ref"]["answer"]}


def accept(store, update_id, message, *, dry_run):
    ignored = {"update_id": update_id, "status": "ignored"}
    chat = message["chat"]["id"]
    cfg = policy(chat)
    user = message.get("from") or {}
    text = (message.get("text") or "").strip()
    if (not cfg or not text or user.get("is_bot") is not False or not user.get("id")
            or not message.get("message_id") or any(k in message for k in
                ("via_bot", "sender_chat", "forward_origin", "forward_date", "external_reply"))):
        return ignored
    topic = message.get("message_thread_id") if message.get("is_topic_message") else None
    room = telegram_room.binding(chat)
    route = route_key(cfg, chat)
    who = speaker_key(cfg, chat, user["id"])
    if room and not dry_run:
        sender = " ".join(filter(None, (user.get("first_name"), user.get("last_name"))))
        with store.transaction() as conn:
            telegram_room.archive(conn.raw, chat, room, message["message_id"], topic,
                                  sender or user.get("username") or "群成员", text, speaker=who[:12])
    if not cfg["resident"] or (str(chat) in cfg.get("policies", {}) and not room):
        return ignored
    parent = message.get("reply_to_message") or {}
    reply = (parent.get("from") or {}).get("id") == cfg["bot_id"]
    prefix = "/ask@" + cfg["username"].lower()
    head = text.split(maxsplit=1)
    if head[0].lower() == prefix and len(head) == 2:
        question, trigger = head[1], "定向命令"
    elif text.startswith("/"):
        return ignored
    else:
        question = mention(message, cfg["username"])
        trigger = "提及机器人"
        if question is None:
            if not reply:
                return ignored
            question, trigger = text, "回复机器人"
    if not question or question.startswith("/") or re.search(
            r"(?i)(?:^|\s)/(?:route|stop|history|now|home|queue|refresh|where)\b", question):
        return ignored
    if dry_run:
        return {"update_id": update_id, "status": "support_preview"}
    conversation = digest(route, topic, who)
    task_id = digest("telegram", cfg["bot_id"], chat, message["message_id"])
    with store.transaction() as conn:
        if trigger == "回复机器人" and not previous(conn, conversation, parent.get("message_id")):
            return ignored
        if update_id and not store.mark_update_processed(update_id):
            return dict(ignored, status="duplicate")
        # Only the existing Telegram poller admits updates.
        recent = conn.execute(
            f"SELECT count(*) AS total, count(*) FILTER(WHERE payload->>'sender'=?) AS sender_count "
            f"FROM {outbound.table()} WHERE kind=? AND subject=? AND created_at>now()-interval '1 minute'",
            (who, KIND, route)).fetchone()
        if recent["total"] >= 20 or recent["sender_count"] >= 4:
            return dict(ignored, status="rate_limited")
        notice = ""
        if support.SENSITIVE.search(question):
            notice = support.REDACT
        elif len(question) > 2400:
            notice = "请缩短到 2400 字以内，保留版本、环境和关键现象。"
        data = dict(channel="Telegram", group=route[:10], sender=who[:12],
                    trigger=trigger, question=question, history_available=bool(room or reply)) if not notice else {}
        payload = dict(chat_id=chat, topic=topic, message_id=message["message_id"], sender=who,
                       conversation=conversation, data=data, notice=notice, room=room,
                       parent=parent.get("message_id") if reply else None)
        admitted = outbound.tasks.enqueue(conn.raw, kind=KIND, task_id=task_id, payload=payload,
                                          actor=cfg["bridge"], subject=route)
    return dict(ignored, status="support_queued" if admitted else "duplicate")


def run(task_id, payload):
    job = current_attempt()
    if job["progress"].get("dispatch_started"):
        return TaskFailure("Telegram support send receipt unavailable")
    try:
        return advance(RouterStore(), job, TelegramClient(), PortalClient())
    except Exception:
        # Transport exceptions may contain a URL, token or private diagnostic.
        return TaskRetry(10, "Support transport unavailable")


def advance(store, job, client, portal):
    payload = job["payload"]
    chat = payload["chat_id"]
    cfg = policy(chat)
    if (not cfg or job["subject"] != route_key(cfg, chat) or job["actor"] != cfg["bridge"]
            or payload.get("room") != telegram_room.binding(chat)):
        return TaskFailure("Support route disabled")
    if cfg.get("authorized"):
        from management_portal import permission_system
        if not permission_system.allows_elements(cfg["bridge"], [("CreateChatroomMessage", payload["room"]),
                                                                  ("ListChatroomMessages", payload["room"])]):
            return TaskFailure("Room access revoked")
    target = cfg["resident"]
    mid = "msg_" + job["task_id"]

    def call(instruction, key="", **kwargs):
        return portal.call(cfg["bridge"], instruction, kwargs, key=key)

    def mark(flag):
        with store.transaction() as conn:
            return outbound.tasks.record(conn.raw, KIND, job["task_id"],
                match=outbound.tasks.Match(attempt=job, uncancelled=True, unexpired=True,
                                           unless_progress={flag: True}),
                merge={"progress": {flag: True}})

    answer, review = payload["notice"], None
    def correct_bot():
        identity = client.get_me()["result"]
        return identity["id"] == cfg["bot_id"] and identity["username"].lower() == cfg["username"].lower()

    followup = job["progress"].get("history_request")
    if followup:
        mid = "msg_" + digest(mid, "history")
    submitted = job["progress"].get("submitted")
    if not submitted and not correct_bot():
        return TaskFailure("Telegram support identity changed")
    if not answer:
        if not submitted:
            if not support.submit(call, target, mid, support.prompt(payload["data"], cfg.get("guide")), cfg["settings_revision"]):
                return TaskFailure("Support resident configuration or receipt mismatch")
            if not mark("submitted"):
                return 2
        result = support.observe(call, target, mid)
        if result is None:
            return min(10, 2 + job["attempts"])
        answer, review = result
        if not answer and not followup and payload["data"].get("history_available"):
            context = telegram_room.context(call, cfg, payload, before=job.get("created_at"))
            with store.transaction() as conn:
                prior = previous(conn, payload["conversation"], payload["parent"]) if payload.get("parent") else None
            data = dict(payload["data"], history_available=False, previous=prior, history=context)
            next_mid = "msg_" + digest(mid, "history")
            if not support.submit(call, target, next_mid, support.prompt(data, cfg.get("guide")), cfg["settings_revision"]):
                return TaskFailure("Support history request rejected")
            mark("history_request")
            return 2
        if not answer:
            answer = "请补充所指的具体问题和必要的脱敏信息。"
    if submitted and cfg.get("authorized"):
        snapshot = call("GetResidentTextInputSnapshot", resident_id=target, text="公开答疑配置检查")
        if not support.safe_snapshot(snapshot, cfg["settings_revision"]):
            return TaskFailure("Support resident settings changed")
    if (submitted and not correct_bot()) or cfg != policy(chat):
        return TaskFailure("Support route changed")
    params = dict(chat_id=chat, text=answer, link_preview_options=json.dumps({"is_disabled": True}),
                  reply_parameters=json.dumps({"message_id": payload["message_id"],
                                               "allow_sending_without_reply": False}))
    if payload.get("room"):
        params.update(telegram_room.telegram_text(cfg.get("name") or "群聊值守", answer))
    if payload["topic"] is not None:
        params["message_thread_id"] = payload["topic"]
    if not mark("dispatch_started"):
        return 2
    try:
        sent = client.call("sendMessage", params)["result"]["message_id"]
    except Exception:
        return TaskFailure("Telegram support send receipt unavailable")
    receipt = {"message_id": sent}
    if not payload["notice"] and answer != support.RETRY:
        receipt["answer"] = answer
    if review:
        # Sanitized candidate remains in the duty conversation, never sent to development automatically.
        receipt["review_key"] = digest(*(review[k].casefold().strip()
                                         for k in ("kind", "version", "environment", "steps", "actual")))
        receipt["input"] = mid
    with store.transaction() as conn:
        if payload.get("room") and payload["room"] == telegram_room.binding(chat):
            telegram_room.archive(conn.raw, chat, payload["room"], sent, payload["topic"], cfg.get("name") or "群聊值守", answer)
        outbound.transition(conn, job, state="succeeded", result=receipt)
