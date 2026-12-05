"""Replayable edits to a map's ordered directions and relations."""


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
