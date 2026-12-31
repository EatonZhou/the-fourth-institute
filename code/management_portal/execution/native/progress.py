"""User-facing progress attached to primary native socket tool calls."""

from .tool_events import _arguments, _mapping, _FAILED_STATUSES

# Native names only. In particular, a SendMessage summary is for its recipient.
_TODOS = {
    ("claude", "TodoWrite"): "content",
    ("kimi", "TodoList"): "title",
    ("dsh", "todo_write"): "content",
    ("opencode", "todowrite"): "content",
}
_COMMANDS = {("claude", "Bash"), ("kimi", "Bash"), ("opencode", "bash")}
_TASK_UPDATE = ("claude", "TaskUpdate")
_SUPPORTED = _COMMANDS.union(_TODOS, {_TASK_UPDATE})


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _call(provider, event, item):
    if (item.get("namespace") or item.get("tool_namespace") or item.get("success") is False
            or _text(item.get("status")).casefold() in _FAILED_STATUSES):
        return None
    if event.get("method") in ("item/started", "item/completed"):
        if provider == "claude" and item.get("type") == "commandExecution":
            return item.get("id"), "Bash", item
        if provider == "kimi" and item.get("type") == "toolCall":
            return item.get("id"), item.get("name"), item.get("input")
        if provider in ("dsh", "opencode") and item.get("type") == "dynamicToolCall":
            return item.get("id"), item.get("tool"), item.get("arguments")
    elif provider == "claude" and event.get("type") == "response_item":
        payload = _mapping(event.get("payload"))
        if payload.get("type") == "function_call" and not payload.get("namespace"):
            return payload.get("call_id"), payload.get("name"), payload.get("arguments")
    return None


class AuthoredProgress:
    """Project only explicit, model-written descriptions. Never parse a result."""

    def __init__(self, provider):
        self.provider = provider
        self.seen = set()
        self.current = ()
        self.last = ""

    def observe(self, event, turn_id):
        params = _mapping(event.get("params"))
        item = _mapping(params.get("item"))
        if event.get("method") == "item/completed" and item.get("type") == "agentMessage":
            self.last = _text(item.get("text"))
            return
        call = _call(self.provider, event, item)
        if not call:
            return
        call_id, name, raw = call
        if not _text(call_id) or not _text(name) or (turn_id, call_id) in self.seen:
            return
        key = self.provider, name
        if key not in _SUPPORTED:
            return
        args = _arguments(raw)
        if key in _TODOS and isinstance(args.get("todos"), list):
            active = []
            for row in args["todos"]:
                if not isinstance(row, dict) or row.get("status") != "in_progress":
                    continue
                title = _text(row.get("activeForm")) if self.provider == "claude" else ""
                title = title or _text(row.get(_TODOS[key]))
                if title and title not in active:
                    active.append(title)
            # Preserve the original position in the call even if replay begins
            # with a different set of previously delivered titles.
            texts = [title if title not in self.current else "" for title in active]
            self.current = tuple(active)
        elif key in _COMMANDS:
            description = _text(args.get("description"))
            if not description:
                return  # A completed transcript frame can supply the arguments.
            texts = [] if description == _text(args.get("command")) or description in self.current else [description]
        elif key == _TASK_UPDATE and args.get("status") == "in_progress":
            texts = [_text(args.get("activeForm")) or _text(args.get("subject"))]
        else:
            return
        self.seen.add((turn_id, call_id))
        for index, text in enumerate(texts):
            if not text or text == self.last or "```" in text:
                continue
            self.last = text
            message = {"id": f"{turn_id}:progress:{call_id}:{index}", "type": "agentMessage",
                       "portal_assigned_id": True, "phase": "commentary", "text": text}
            yield {"method": "item/completed", "params": {
                "threadId": params.get("threadId", ""), "turnId": turn_id, "item": message,
            }}
