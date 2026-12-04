"""Move the five Society publication queues in the offline upgrade transaction."""

from psycopg.types.json import Jsonb

from management_common.portal.database import _database_schema
from management_common.tasks import store
from management_portal.society_service import publication_tasks as tasks
from management_portal.society_service.lineage.data_projection_outbox import snapshot


def _content(c, old, kind):
    table = tasks.table()
    for row in c.execute(f"SELECT * FROM {old} ORDER BY task_id").fetchall():
        if kind == "society.resident_terminal":
            payload = row["fact"]
            subject = payload["fact"]["resident_id"]
            actor = payload["fact"].get("actor", "")
            receipt = {}
        else:
            facts = dict(row["facts"])
            receipt = {key: facts.pop(key) for key in ("notice_id", "notice_recipient") if key in facts}
            payload = {"operation": row["operation"], "facts": facts}
            subject = facts.get("resident_id") or facts.get("member_id") or facts.get("lineage_id") or ""
            actor = facts.get("actor", "")
        if bool(row["failure"]):
            changed = c.execute(
                f"""UPDATE {table} SET state='failed',ended_at=coalesce(ended_at,updated_at),
                 lease_owner=NULL,lease_until=NULL,last_error=%s WHERE kind=%s AND task_id=%s""",
                (row["failure"], kind, row["task_id"]),
            ).rowcount
            if not changed:
                raise ValueError(f"Missing task for {kind}/{row['task_id']}")
        result = c.execute(
            f"""UPDATE {table} SET payload=%s,subject=%s,actor=%s,
            result_ref=result_ref || %s, last_error=coalesce(nullif(last_error,''),%s,'')
            WHERE kind=%s AND task_id=%s AND (payload='{{}}'::jsonb OR payload=%s)""",
            (
                Jsonb(payload),
                subject,
                actor,
                Jsonb(receipt),
                row.get("last_error"),
                kind,
                row["task_id"],
                Jsonb(payload),
            ),
        )
        if result.rowcount != 1:
            raise ValueError(f"Missing or conflicting task for {kind}/{row['task_id']}")
    # Previously an acknowledgement deleted the content row. The old scanner
    # could still hold the lease in the gap before its own acknowledgement.
    c.execute(
        f"""UPDATE {table} t SET
        state=CASE WHEN state IN {tasks.ACTIVE} THEN 'succeeded' ELSE state END,
        ended_at=coalesce(ended_at,updated_at), lease_owner=NULL,lease_until=NULL,
        result_ref=result_ref || '{{"legacy_content_acknowledged":true}}'::jsonb
        WHERE kind=%s AND payload='{{}}'::jsonb AND NOT EXISTS
        (SELECT 1 FROM {old} o WHERE o.task_id=t.task_id)""",
        (kind,),
    )


def _publications(c, old, kind):
    ordering = "execution_id" if kind == tasks.RELEASE else "revision,resident_id"
    max_revision = 0
    for row in c.execute(f"SELECT * FROM {old} ORDER BY {ordering}").fetchall():
        rid = row["resident_id"]
        if kind == tasks.RELEASE:
            key, actor = row["execution_id"], row["actor"]
            payload = {"execution_id": key, "resident_id": rid, "actor": actor}
        elif kind == tasks.PROJECTION:
            revision = row["revision"]
            max_revision = max(max_revision, revision)
            key = f"{rid}:{revision}"
            record = row["payload_json"]
            actor = str(record.get("updated_by") or record.get("created_by") or "")
            payload = {
                "resident_id": rid,
                "revision": revision,
                "record": snapshot(record),
                "stream": "projection:" + rid,
            }
        else:
            revision, mid = row["revision"], row["message_id"]
            max_revision = max(max_revision, revision)
            key, actor = f"{rid}:{revision}:{mid}", ""
            payload = {
                "resident_id": rid,
                "revision": revision,
                "message_id": mid,
                "terminal_pending": row["terminal_pending"],
                "stream": "delivery:" + rid,
                "publication": "message:" + mid if mid else "state",
            }
        inserted = store.enqueue(c, kind=kind, task_id=key, subject=rid, actor=actor, payload=payload)
        if inserted and kind == tasks.PROJECTION:
            leased = bool(row["lease_token"] and row["lease_until"])
            c.execute(
                f"""UPDATE {tasks.table()} SET created_at=coalesce(%s,created_at),
                updated_at=coalesce(%s,updated_at),next_attempt_at=%s,attempts=%s,last_error=%s,
                state=%s,lease_owner=%s,lease_until=%s WHERE kind=%s AND task_id=%s""",
                (
                    row["enqueued_at"],
                    row["enqueued_at"],
                    row["available_at"],
                    row["attempt_count"],
                    row["last_error"],
                    "running" if leased else "queued",
                    row["lease_token"] if leased else None,
                    row["lease_until"] if leased else None,
                    kind,
                    key,
                ),
            )
        result = store.read_task(c, kind, key)
        if not result or result["payload"] != payload:
            raise ValueError(f"Publication migration mismatch for {kind}/{key}")
    return max_revision


def migrate(connection):
    society = _database_schema("society")
    groups = (
        ("resident_terminal_outbox", "society.resident_terminal"),
        ("society_followups", "society.followup"),
        ("resident_resource_projection_outbox", tasks.PROJECTION),
        ("resident_delivery_work", tasks.DELIVERY),
        ("resident_execution_release_work", tasks.RELEASE),
    )
    converted = {}
    max_revision = 0
    with connection.transaction():
        for name, kind in groups:
            old = f'"{society}".{name}'
            if not connection.execute("SELECT to_regclass(%s) AS t", (old,)).fetchone()["t"]:
                continue
            connection.execute(f"LOCK TABLE {old} IN ACCESS EXCLUSIVE MODE")
            converted[name] = connection.execute(f"SELECT count(*) AS n FROM {old}").fetchone()["n"]
            if name in {"resident_terminal_outbox", "society_followups"}:
                _content(connection, old, kind)
            else:
                max_revision = max(max_revision, _publications(connection, old, kind))
        if max_revision:
            sequence = f'"{society}".resident_execution_revision'
            row = connection.execute(f"SELECT last_value,is_called FROM {sequence}").fetchone()
            if row["last_value"] <= max_revision:
                connection.execute(f"ALTER SEQUENCE {sequence} RESTART WITH {int(max_revision) + 1}")
        for name in converted:
            connection.execute(f'DROP TABLE "{society}".{name}')
    return converted
