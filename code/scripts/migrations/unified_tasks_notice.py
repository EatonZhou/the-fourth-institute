"""Offline migration for Notice Board. The caller owns the transaction."""
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from management_common.database.time import instant
from management_common.portal.database import _database_schema
from management_portal.features.notice_board import classification_store as notice


def migrate(connection):
    source = f'"{_database_schema("portal_notice")}"'
    old = f'{source}.classification_jobs'
    if not connection.execute("SELECT to_regclass(%s) AS name", (old,)).fetchone()["name"]:
        return 0
    connection.execute(f"LOCK TABLE {old} IN ACCESS EXCLUSIVE MODE")
    count = 0
    for row in connection.execute(f"SELECT * FROM {old} ORDER BY post_id"):
        item = {**row["document_json"], "revision": row["revision"]}
        post_id = row["post_id"]
        if item["post_id"] != post_id or item["status"] != row["status"]:
            raise ValueError(f"Classification identity mismatch: {post_id}")
        payload, progress, result = notice.parts(item)
        prior = connection.execute(f"SELECT * FROM {notice.table()} WHERE kind=%s AND task_id=%s FOR UPDATE",
                                   (notice.TASK_KIND, post_id)).fetchone()
        created = instant(item.get("created_at")) or (prior and prior["created_at"])
        if created is None:
            raise ValueError(f"Missing original classification time: {post_id}")
        updated = instant(item.get("updated_at")) or created
        state = notice.TERMINAL.get(item["status"])
        if prior:
            if (prior["payload"] not in ({}, payload) or prior["subject"] not in ("", post_id)
                    or prior["owner_service"] != "Web" or prior["actor"] not in ("", "portal")):
                raise ValueError(f"Conflicting task owner or input: {post_id}")
            if not state and prior["state"] in {"failed", "succeeded", "cancelled"}:
                raise ValueError(f"Active classification with terminal scheduler receipt: {post_id}")
        else:
            notice.tasks.enqueue(connection, kind=notice.TASK_KIND, task_id=post_id, payload=payload,
                                 subject=post_id, actor="portal", deadline_at=created + notice.CLASSIFICATION_TIMEOUT)
        retry = item.get("retry_after")
        due = datetime.fromtimestamp(float(retry), timezone.utc) if retry else None
        connection.execute(f"""UPDATE {notice.table()} SET
            subject=%s, actor='portal', payload=%s, progress=%s, result_ref=%s,
            state=COALESCE(%s,state), created_at=%s, updated_at=%s, ended_at=%s, last_error=%s,
            next_attempt_at=greatest(next_attempt_at,%s),
            lease_owner=CASE WHEN %s THEN NULL ELSE lease_owner END,
            lease_until=CASE WHEN %s THEN NULL ELSE lease_until END WHERE kind=%s AND task_id=%s""",
            (post_id, Jsonb(payload), Jsonb(progress), Jsonb(result), state, created, updated,
             updated if state else None, item.get("last_error",""), due, bool(state), bool(state),
             notice.TASK_KIND, post_id))
        copied = notice.document(notice.tasks.read_task(connection, notice.TASK_KIND, post_id))
        if (copied["status"] != item["status"] or copied["post_id"] != post_id
                or notice.parts(copied) != (payload, progress, result)):
            raise RuntimeError(f"Classification receipt verification failed: {post_id}")
        count += 1
    connection.execute(f"DROP TABLE {old}")
    connection.execute(f"DROP TABLE IF EXISTS {source}.classification_revision")
    return count
