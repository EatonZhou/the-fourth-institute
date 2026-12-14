"""Lossless queue event payloads. Only the event introducing an item version stores its body."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from typing import Any

from .conversation_records import QUEUE_CHANGED, compact_json


def _key(item):
    return sha256(compact_json(item).encode()).hexdigest()


def _pack(item):
    # A text preview may be abbreviated or normalized. Elide only the
    # exact duplicate and preserve whitespace, captions and other parts.
    parts = item.get("content_parts") or []
    if parts and parts[0].get("type") == "text" and parts[0].get("text") == item.get("content_preview"):
        return {k: v for k, v in item.items() if k != "content_preview"}
    return item


def _unpack(value):
    item = deepcopy(value)
    if "content_preview" not in item:
        item["content_preview"] = item["content_parts"][0]["text"]
    return item


def encode(connection, queue: dict[str, Any], revision: int) -> dict | None:
    """Compare under the Conversation lock. Every reference goes straight to a body, never a chain."""
    rid = queue["resident_id"]
    previous = connection.execute("""
        SELECT cursor, payload_json->'queue_refs' AS refs, payload_json->'queue' AS legacy
        FROM (VALUES (%s::text)) target(resident_id)
        LEFT JOIN LATERAL (
            SELECT cursor, payload_json FROM conversation_events
            WHERE resident_id=target.resident_id AND event_type=%s AND subject_id=''
            ORDER BY cursor DESC LIMIT 1
        ) latest ON true
        WHERE coalesce((SELECT revision FROM resident_execution_work
                        WHERE resident_id=target.resident_id), 0)=%s
    """, (rid, QUEUE_CHANGED, revision)).fetchone()
    if not previous or previous["legacy"] == queue:
        return None
    if previous["cursor"] is None and queue == {"resident_id": rid, "items": []}:
        return None
    old = previous["refs"] or {}
    owners = {key: source or previous["cursor"] for group in old.values() for key, source in group}
    refs, values = {}, {}
    for group in ("items", "receiving"):
        if group not in queue:
            continue
        refs[group] = []
        for item in queue[group]:
            key = _key(item)
            source = owners.get(key)
            if not source:
                values[key] = _pack(item)
            refs[group].append([key, source])
    if (refs.keys() == old.keys() and all(
        [key for key, _ in group] == [key for key, _ in old[name]] for name, group in refs.items()
    )):
        return None
    return {"queue_refs": refs, "queue_values": values}


def expand(database, events):
    """Hydrate an arbitrary relay or replay page with at most one extra batch read."""
    snapshots = [e for e in events if e["event_type"] == QUEUE_CHANGED and "queue_refs" in (e.get("payload") or {})]
    if not snapshots:
        return
    bodies = {(e["resident_id"], e["cursor"]): e["payload"]["queue_values"] for e in snapshots}
    missing = {(e["resident_id"], source) for e in snapshots
               for entries in e["payload"]["queue_refs"].values() for _, source in entries if source} - bodies.keys()
    if missing:
        residents, cursors = zip(*sorted(missing))
        with database.read() as connection:
            rows = connection.execute("""
                SELECT resident_id, cursor, payload_json->'queue_values' AS entries
                FROM conversation_events JOIN unnest(%s::text[], %s::bigint[]) wanted(resident_id, cursor)
                USING(resident_id, cursor) WHERE event_type=%s
            """, (list(residents), list(cursors), QUEUE_CHANGED)).fetchall()
        bodies.update({(row["resident_id"], row["cursor"]): row["entries"] or {} for row in rows})
    for event in snapshots:
        rid = event["resident_id"]
        queue = {"resident_id": rid}
        try:
            for name, entries in event["payload"]["queue_refs"].items():
                queue[name] = [_unpack(bodies[rid, source or event["cursor"]][key]) for key, source in entries]
        except KeyError:
            # A missing historical body requires a snapshot, never the current
            # queue substituted at an earlier cursor.
            event.pop("payload", None)
            event["payload_omitted"] = True
        else:
            event["payload"] = {"queue": queue}
