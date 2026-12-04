"""Notice classification receipts projected from the Web-owned task."""
from contextlib import contextmanager
from datetime import timedelta

from psycopg.types.json import Jsonb

from management_common.database.time import instant, iso_time
from management_common.portal.database import _database_schema
from management_common.tasks import store as tasks
from .store import database as notice_database

TASK_KIND = "notice_board.classify"
ACTIVE = frozenset({"pending", "claiming", "submitted", "workflow_pending"})
CLASSIFICATION_TIMEOUT = timedelta(days=1)
TERMINAL = {"completed": "succeeded", "stale": "cancelled", "failed": "failed", "cancelled": "cancelled"}


def table():
    return f'"{_database_schema("business_tasks")}".tasks'


def database():
    return notice_database().database


def parts(document):
    """Keep submission generation distinct from scanner acquisition count."""
    payload = {k: document[k] for k in ("source_fingerprint", "source_revision", "selected_category") if k in document}
    progress = {k: v for k, v in document.items() if k not in {
        *payload, "category", "post_id", "status", "attempts", "created_at", "updated_at",
        "last_error", "retry_after", "lease_until", "lease_owner"}}
    progress["submission_generation"] = int(document.get("attempts") or 0)
    status = document["status"]
    result = {}
    if status in ACTIVE:
        progress["phase"] = status
    elif status in TERMINAL:
        result["post_id"] = document["post_id"]
        if status == "stale":
            result["superseded"] = True
        if document.get("category"):
            progress["applied_category"] = document["category"]
    else:
        raise ValueError(f"Unknown classification state {status}")
    return payload, progress, result


def document(row):
    if not row:
        return None
    progress = dict(row["progress"] or {})
    phase = progress.pop("phase", "pending")
    result = row["result_ref"] or {}
    category = progress.pop("applied_category", None)
    terminal = {"succeeded": "completed", "cancelled": "stale" if result.get("superseded") else "cancelled",
                "failed": "failed"}
    return {**row["payload"], "attempts": progress.pop("submission_generation", 0), **progress,
            "status": terminal.get(row["state"], phase), "post_id": row["task_id"],
            "created_at": iso_time(row["created_at"]), "updated_at": iso_time(row["updated_at"]),
            "last_error": row["last_error"], **({"category": category} if category else {})}


def create_job(connection, post, fingerprint):
    tasks.enqueue(connection, kind=TASK_KIND, task_id=post["post_id"], subject=post["post_id"], actor="portal",
                  payload={"source_fingerprint": fingerprint, "source_revision": post["notification_revision"],
                           "selected_category": post["category"]},
                  deadline_at=instant(post["created_at"]) + CLASSIFICATION_TIMEOUT)


class Writer:
    def __init__(self, connection):
        self.connection = connection

    def get(self, post_id):
        attempt = tasks.current_attempt()
        predicate = ""
        args = [TASK_KIND, post_id]
        if attempt:
            if (attempt["kind"], attempt["task_id"]) != (TASK_KIND, post_id):
                raise ValueError("Mismatched classification claim")
            predicate = (" AND state=%s AND lease_owner=%s AND attempts=%s"
                         " AND lease_until>clock_timestamp() AND cancel_requested_at IS NULL")
            if attempt["state"] == "running":
                predicate += " AND deadline_at>clock_timestamp()"
            args.extend([attempt["state"], attempt["lease_owner"], attempt["attempts"]])
        return document(self.connection.execute(
            f"SELECT * FROM {table()} WHERE kind=%s AND task_id=%s{predicate} FOR UPDATE", args).fetchone())

    def put(self, post_id, item):
        if item["post_id"] != post_id:
            raise ValueError("Classification identity mismatch")
        _, progress, result = parts(item)
        progress["revision"] = int(item.get("revision") or 0) + 1
        state = TERMINAL.get(item["status"])
        self.connection.execute(f"""UPDATE {table()} SET progress=%s, result_ref=%s,
            last_error=%s, updated_at=clock_timestamp(), state=coalesce(%s,state),
            ended_at=CASE WHEN %s THEN clock_timestamp() ELSE ended_at END,
            lease_owner=CASE WHEN %s THEN NULL ELSE lease_owner END,
            lease_until=CASE WHEN %s THEN NULL ELSE lease_until END
            WHERE kind=%s AND task_id=%s AND state IN ('queued','running','expiring')""",
            (Jsonb(progress), Jsonb(result), item.get("last_error", ""), state,
             bool(state), bool(state), bool(state), TASK_KIND, post_id))


@contextmanager
def writer():
    with database().transaction() as connection:
        yield Writer(connection)


def documents():
    with database().read_current() as connection:
        return {row["task_id"]: document(row) for row in connection.execute(
            f"SELECT * FROM {table()} WHERE kind=%s ORDER BY task_id", (TASK_KIND,))}


def get(post_id):
    with database().read_current() as connection:
        return document(tasks.read_task(connection, TASK_KIND, post_id))
