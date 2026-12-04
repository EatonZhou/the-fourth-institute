"""Read task history as the initiating principal or as a reader of the current subject."""
import json
from datetime import datetime

from management_common.tasks import store
from management_common.portal.database import portal_database
from management_portal import permission_system
from management_portal.hatg.contracts import invalid, not_found


def _visible(rows, caller, service):
    candidates = {r["subject"] for r in rows if r["actor"] != caller and r["subject"]}
    permitted = sorted(permission_system.permitted_ids(caller, "ReadResource", "address", candidates)) if candidates else []
    readable = set()
    for offset in range(0, len(permitted), 100):
        subjects = permitted[offset:offset+100]
        refs = service.references(subjects, actor=caller)["items"]
        readable.update(subject for subject, ref in zip(subjects, refs, strict=True)
                        if ref["status"] == "available" and ref["reference"].get("exists") is not False)
    return [r for r in rows if (caller and r["actor"] == caller) or r["subject"] in readable]


def visible_changes(actor, keys):
    from management_portal.resources import get_resource_service

    kinds, ids = zip(*sorted(keys))
    with portal_database(schema="business_tasks").read() as connection:
        rows = connection.execute("""
            SELECT t.kind,t.task_id,t.subject,t.actor FROM tasks t
            JOIN unnest(%s::text[],%s::text[]) AS k(kind,task_id) USING(kind,task_id)
            ORDER BY t.kind,t.task_id""", (list(kinds), list(ids))).fetchall()
    return [{key: row[key] for key in ("kind", "task_id", "subject")}
            for row in _visible(rows, actor, get_resource_service())]


def _public(row):
    return {k: v.isoformat() if isinstance(v, datetime) else v for k, v in row.items()}


def get(inv, service):
    with store.database().read() as conn:
        row = store.read_task(conn, inv.argument("kind"), inv.argument("task_id"), public_only=True)
    if not row or not _visible([row], inv.caller, service):
        raise not_found("任务不存在或不可读取")
    return {"task": _public(row)}


def _position(row):
    return [row["created_at"].isoformat(), row["kind"], row["task_id"]]


def _cursor(value):
    if not value:
        return None
    try:
        items = json.loads(value)
        if not isinstance(items, list) or len(items) != 3 or not all(isinstance(x, str) and x for x in items):
            raise ValueError
        stamp = datetime.fromisoformat(items[0])
        if stamp.utcoffset() is None:
            raise ValueError
        return (stamp, items[1], items[2])
    except (ValueError, TypeError):
        raise invalid("无效的任务列表游标") from None


def list_tasks(inv, service):
    subject = inv.argument("subject") or ""
    actor = inv.argument("actor") or ""
    if not subject and not actor:
        raise invalid("至少指定任务对象或发起者")
    limit = inv.argument("limit") or 50
    after = _cursor(inv.argument("cursor"))
    items = []
    while len(items) <= limit:
        with store.database().read() as conn:
            rows = store.list_tasks(conn, subject=subject or None, actor=actor or None,
                                    unfinished=bool(inv.argument("unfinished")), after=after,
                                    limit=100, public_only=True)
        items.extend(_visible(rows, inv.caller, service))
        if len(rows) < 100:
            break
        after = _position(rows[-1])
    result = {"items": [_public(row) for row in items[:limit]]}
    if len(items) > limit:
        result["next_cursor"] = json.dumps(_position(items[limit-1]), separators=(",", ":"))
    return result
