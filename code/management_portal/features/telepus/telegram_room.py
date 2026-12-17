"""One-to-one public text bridges. Only human posts originate outbound sends."""
import json
import re

from management_common.tasks.attempts import TaskFailure, TaskRetry, current_attempt
from . import outbound_tasks as outbound
from .group_support import SENSITIVE, digest, policy, route_key
from .portal_client import PortalClient
from .configuration import setting
from .telegram_client import TelegramClient


def binding(chat, cfg):
    rooms = (cfg or {}).get("chatrooms", {})
    if isinstance(rooms, dict):
        room = rooms.get(str(chat))
        if (isinstance(room, str) and re.fullmatch("chatroom_[0-9a-f]{12}", room)
                and sum(value == room for value in rooms.values()) == 1):
            return room


def route(chat, room, cfg):
    if not cfg:
        return ""
    if cfg.get("binding_key"):
        return digest(cfg["bot_id"], chat, room, cfg["bridge"], cfg["binding_key"])
    return digest(route_key(cfg, chat), room)


def label(name):
    return re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "", name)[:64]


def quote(chat, topic, sender, text, *, mid=None, speaker="bot"):
    # A fenced block is inert to Chatroom's Markdown @ parser, including @everyone.
    title = f"Telegram {chat} · {topic or 0} · {label(sender)}"
    if mid is not None:
        title = f"Telegram/v2 {chat} · {topic or 0} · [{mid}:{speaker}] · {label(sender)}"
    content = title + "\n" + text
    fence = "\x60" * max([3] + [len(m) + 1 for m in re.findall(r"\x60+", content)])
    return fence + "\n" + content + "\n" + fence


def external_source(room, author, text):
    """Only the configured bridge in the designated room may claim this badge."""
    match = re.fullmatch(r"(\x60{3,})\nTelegram(?P<modern>/v2)? (?P<group>-[0-9]{1,20}) · ([0-9]+) · ([^\n]*)\n(.+)\n\1", text, re.S)
    if not match:
        return None
    chat = int(match["group"])
    cfg = policy(chat)
    if not cfg or author != cfg["bridge"] or binding(chat, cfg) != room:
        return None
    head = match[5]
    if match["modern"]:
        # Only the bridge writes the bot stamp. A Telegram nickname (including
        # one that looks like a stamp) must never select a Resident identity.
        if cfg["resident"] and re.match(r"^\[[0-9]+:bot\] · ", head):
            return dict(kind="resident", id=cfg["resident"], name=cfg.get("name") or "群聊值守",
                        sender="", topic=match[4], body=match[6])
        head = re.sub(r"^\[[0-9]+:(?:bot|[a-f0-9]{12})\] · ", "", head)
    return dict(id=f"telegram:{chat}", name="Telegram 群聊", sender=label(head),
                topic=match[4], body=match[6])


def telegram_text(sender, body, config=None):
    if config is None:
        config = setting("telegram_group_support") or {}
    source = config.get("source_label") if isinstance(config, dict) else None
    title = (label(source).strip() if isinstance(source, str) else "") or "Portal"
    prefix = f"{title} · "
    offset = len(prefix.encode("utf-16-le")) // 2
    name = label(sender) or "Portal"
    return dict(text=f"{prefix}{name}\n\n{body}", entities=json.dumps([
        dict(type="italic", offset=0, length=offset),
        dict(type="bold", offset=offset, length=len(name.encode("utf-16-le")) // 2),
    ]))


def enqueue(connection, chat, room, key, direction, text, *, cfg, **extra):
    subject = route(chat, room, cfg)
    outbound.tasks.enqueue(connection, kind=outbound.ROOM, task_id=digest(subject, direction, key),
                           subject=room, payload=dict(chat=chat, room=room, route=subject,
                           lane=subject + direction, direction=direction, text=text, **extra))


def archive(connection, chat, room, mid, topic, sender, text, *, cfg, speaker="bot"):
    if SENSITIVE.search(text) or SENSITIVE.search(sender):
        sender, text = "已脱敏", "［敏感消息已省略］"
    enqueue(connection, chat, room, mid, "in", quote(chat, topic, sender, text, mid=mid, speaker=speaker), cfg=cfg)


def on_post(connection, room, author, message_id, text):
    config = setting("telegram_group_support") or {}
    if not isinstance(config, dict) or not text.strip() or SENSITIVE.search(text):
        return
    rooms = config.get("chatrooms")
    if not isinstance(rooms, dict):
        return
    for chat in config.get("group_ids") or []:
        if rooms.get(str(chat)) != room:
            continue
        cfg = policy(chat, config)
        if cfg and binding(chat, cfg) == room and cfg["bridge"] != author:
            # Split before enqueue. Each part has an individually fenced receipt.
            for pos in range(0, len(text), 1800):
                enqueue(connection, chat, room, [message_id, pos], "out", source=message_id, cfg=cfg,
                        **telegram_text(author, text[pos:pos + 1800], config))
            return


def run(task_id, payload):
    job = current_attempt()
    chat, room = payload["chat"], payload["room"]
    if job["progress"].get("sending"):
        return TaskFailure("Telegram receipt uncertain")
    cfg = policy(chat)
    if not cfg or binding(chat, cfg) != room or payload["route"] != route(chat, room, cfg):
        return TaskFailure("Binding removed")
    if cfg.get("authorized"):
        from management_portal import permission_system
        if not permission_system.allows_elements(cfg["bridge"], [("CreateChatroomMessage", room), ("ListChatroomMessages", room)]):
            return TaskFailure("Room access revoked")
    try:
        if payload["direction"] == "in":
            PortalClient().call(cfg["bridge"], "CreateChatroomMessage", dict(chatroom_id=room,
                content_parts=[dict(type="text", text=payload["text"])]), key="telegram-room:" + task_id)
            return
        client = TelegramClient()
        if client.get_me()["result"]["id"] != cfg["bot_id"] or policy(chat) != cfg:
            return TaskFailure("Bot or room changed")
        with outbound.tasks.database().transaction() as conn:
            if not outbound.tasks.record(conn, outbound.ROOM, task_id,
                    match=outbound.tasks.Match(attempt=job, uncancelled=True, unexpired=True,
                                               unless_progress={"sending": True}),
                    merge={"progress": {"sending": True}}):
                return 2
    except Exception:
        return TaskRetry(15, "Room transport unavailable")
    try:
        client.call("sendMessage", dict(chat_id=chat, text=payload["text"],
                    **({"entities": payload["entities"]} if payload.get("entities") else {}),
                    link_preview_options=json.dumps({"is_disabled": True})))
    except Exception:
        return TaskFailure("Telegram send not confirmed")


def _delivered_posts(messages, room, chat, before):
    """Only the text actually sent to this Telegram group, never private room drafts."""
    from .router_store import RouterStore
    ids = [msg["message_id"] for msg in messages
           if msg.get("role") == "user" and msg.get("message_id")
           and not msg.get("retracted_at") and not msg.get("edited_at")]
    if not ids or not before:
        return {}
    with RouterStore().connect() as conn:
        rows = conn.execute(
            f"SELECT payload->>'source' AS source, payload->>'text' AS body FROM {outbound.table()} "
            "WHERE kind=? AND subject=? AND state='succeeded' AND ended_at < ?::timestamptz "
            "AND payload->>'direction'='out' AND payload->>'chat'=? AND payload->>'room'=? "
            "AND payload->>'source'=ANY(?::text[]) ORDER BY created_at",
            (outbound.ROOM, room, before, str(chat), room, ids)).fetchall()
    posts = {}
    for row in rows:
        # The first chunk includes the public author label. Never read a later
        # Chatroom edit or an unsent part of a split post into the prompt.
        if row["body"] and not SENSITIVE.search(row["body"]):
            posts.setdefault(row["source"], ("Portal 群发言 · " + row["body"])[:450])
    return posts


def context(call, cfg, payload, *, before=None):
    """Read the bound room once, in conversation order, for this public topic."""
    room = binding(payload["chat_id"], policy(payload["chat_id"]))
    if not room or room != payload.get("room"):
        return []
    page = call("ListChatroomMessages", chatroom_id=room, limit=60)
    prefix = f"Telegram {payload['chat_id']} · {payload['topic'] or 0} · "
    versioned = prefix.replace("Telegram ", "Telegram/v2 ")
    # Portal-originated posts go to General, without a message_thread_id.
    posts = {} if payload["topic"] else _delivered_posts(page["messages"], room, payload["chat_id"], before)
    history = []
    for msg in page["messages"]:
        if msg.get("message_id") in posts:
            history.append(posts[msg["message_id"]])
            continue
        if msg.get("author_id") != cfg["bridge"] or msg.get("retracted_at"):
            continue
        for part in msg.get("content_parts", []):
            lines = part.get("text", "").splitlines()
            if len(lines) >= 4 and lines[1].startswith((prefix, versioned)):
                modern = lines[1].startswith(versioned)
                header = lines[1][len(versioned if modern else prefix):]
                stamp = re.match(r"^\[([0-9]+):(bot|[a-f0-9]{12})\] · ", header)
                if modern and stamp:
                    if int(stamp[1]) >= payload.get("message_id", float("inf")):
                        continue
                    speaker = "本人" if stamp[2] == payload.get("sender", "")[:12] else "其他成员"
                    header = ("值守" if stamp[2] == "bot" else speaker) + " · " + header[stamp.end():]
                else:
                    header = "未知身份 · " + header
                history.append((header + "\n" + "\n".join(lines[2:-1]))[:450])
    return history[-10:]
