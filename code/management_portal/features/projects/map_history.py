"""Time comparisons and replay for the research map."""
from datetime import datetime, timezone


def instant(value: str) -> datetime:
    """Compare index timestamps and map revisions on a common UTC timeline."""
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"不是 ISO 8601 时间：{value}") from exc
    return moment.astimezone(timezone.utc) if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def delta(before, after):
    edit = {}
    if before["goal"] != after["goal"]:
        edit["goal"] = after["goal"]
    previous = {item["direction_id"]: item for item in before["directions"]}
    order = [item["direction_id"] for item in after["directions"]]
    if order != list(previous):
        edit["order"] = order
    updated = [item for item in after["directions"] if item != previous.get(item["direction_id"])]
    if updated:
        edit["updated"] = updated
    if before["relations"] != after["relations"]:
        edit["relations"] = after["relations"]
    return edit


def replay(document, edit):
    directions = {item["direction_id"]: item for item in document["directions"]}
    directions.update((item["direction_id"], item) for item in edit.get("updated", ()))
    return {"goal": edit.get("goal", document["goal"]),
            "relations": edit.get("relations", document["relations"]),
            "directions": [directions[key] for key in edit.get("order", directions)]}
