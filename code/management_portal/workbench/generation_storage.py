"""Generation task identity, progress and bounded result contracts."""
from psycopg.types.json import Jsonb

from management_common.database.time import instant, iso_time
from management_common.portal.database import _database_schema
from management_common.tasks.store import current_attempt

GENERATION = "workbench.generation"
TERMINALS = {"completed": "succeeded", "cancelled": "cancelled", "conflict": "failed", "failed": "failed"}


TEXT = (
    "workbench_id", "resident_id", "lineage_id", "message_id",
    "event_source_id", "effect_id", "request_prompt", "event_id",
    "trigger_path_id", "kind",
    "target_lineage_id", "plan_hash", "plan_source", "plan_author",
)
RESPONSE = ("response",)  # Replies are opaque strings stored as JSON string scalars.
TIMES = ("applied_at",)
INTEGERS = ("base_revision", "revision", "target_revision", "page_revision", "applied_revision")
BOOLEANS = ("applied",)
# receipt is the complete workflow submission/recovery handle. It is distinct
# from the Resident's save_receipt/plan_receipt and never flattened into the row.
JSON = ("save_receipt", "receipt", "plan", "apply_receipts", "plan_receipt",
        "plan_history", "pending_save", "pending_apply", "pending_page")
COLUMNS = {"response": "JSONB", **{key: "TEXT" for key in TEXT}, **{key: "BIGINT" for key in INTEGERS},
           **{key: "TIMESTAMPTZ" for key in TIMES},
           **{key: "BOOLEAN" for key in BOOLEANS}, **{key + "_json": "JSONB" for key in JSON}}
DDL = ("CREATE TABLE IF NOT EXISTS generations (id TEXT PRIMARY KEY,"
       + ",".join(key + " " + kind for key, kind in COLUMNS.items()) + ");"
       "CREATE INDEX IF NOT EXISTS generations_workbench ON generations(workbench_id);")


def encode(identity, actor, data):
    api_fields = ("id", "created_by", "created_at", "status", "error", "input_error")
    unknown = set(data) - set(TEXT + RESPONSE + TIMES + INTEGERS + BOOLEANS + JSON + api_fields)
    if unknown:
        raise ValueError("Unknown generation fields: " + ", ".join(sorted(unknown)))
    if data.get("id", identity) != identity or data.get("created_by", actor) != actor:
        raise ValueError("Generation identity is immutable")
    return {"id": identity,
            **{key: data.get(key) for key in TEXT + RESPONSE + INTEGERS + BOOLEANS},
            **{key: instant(data.get(key)) for key in TIMES},
            **{key + "_json": data.get(key) for key in JSON}}


def decode(row):
    return {"id": row["id"], "created_by": row["actor"], "status": status(row),
            "created_at": iso_time(row["created_at"]),
            **({"error": row["last_error"]} if row["last_error"] else {}),
            **({"input_error": row["progress"]["input_error"]} if "input_error" in row["progress"] else {}),
            **{key: row[key] for key in TEXT + RESPONSE + INTEGERS + BOOLEANS if row[key] is not None},
            **{key: iso_time(row[key]) for key in TIMES if row[key] is not None},
            **{key: row[key + "_json"] for key in JSON if row[key + "_json"] is not None}}


def save(connection, identity, actor, data):
    row = encode(identity, actor, data)
    fields = tuple(row)
    connection.execute(
        "INSERT INTO generations (" + ",".join(fields) + ") VALUES ("
        + ",".join(["%s"] * len(fields)) + ") ON CONFLICT(id) DO UPDATE SET "
        + ",".join(key + "=excluded." + key for key in COLUMNS),
        tuple(Jsonb(value) if (key == "response" or key.endswith("_json")) and value is not None else value
              for key, value in row.items()))


def tasks():
    return f'"{_database_schema("business_tasks")}".tasks'


def projection():
    return f"""SELECT g.*, t.actor, t.created_at, t.state, t.progress, t.last_error
               FROM generations g JOIN {tasks()} t ON t.task_id=g.id AND t.kind=%s"""


def status(row):
    state = row["state"]
    step = row["progress"].get("step")
    if state == "failed" and step == "conflict":
        return "conflict"
    if state in ("queued", "running", "expiring"):
        return "submitting" if step == "submission" else "running"
    return "completed" if state == "succeeded" else state


def update_task(connection, job_id, data):
    phase = data["status"]
    if phase not in (*TERMINALS, "running", "submitting"):
        raise ValueError(f"Unknown generation status: {phase}")
    terminal = TERMINALS.get(phase)
    step = {"submitting": "submission", "conflict": "conflict", "running": "awaiting_reply"}.get(phase)
    progress = {"step": step} if step else {}
    if data.get("input_error") is not None:
        progress["input_error"] = data["input_error"]
    connection.execute(f"""UPDATE {tasks()} SET state=coalesce(%s::text,state), progress=%s,
        last_error=%s, updated_at=now(),
        lease_owner=CASE WHEN %s THEN NULL ELSE lease_owner END,
        lease_until=CASE WHEN %s THEN NULL ELSE lease_until END,
        ended_at=CASE WHEN %s THEN coalesce(ended_at,now()) ELSE ended_at END,
        result_ref=jsonb_build_object('generation_id',task_id)
        WHERE kind=%s AND task_id=%s""",
        (terminal, Jsonb(progress), data.get("error") or "",
         bool(terminal), bool(terminal), bool(terminal), GENERATION, job_id))


def check_attempt(connection, identity):
    attempt = current_attempt()
    if attempt is None:
        return
    if (attempt["kind"], attempt["task_id"]) != (GENERATION, identity) or not connection.execute(
        f"""SELECT 1 FROM {tasks()} WHERE kind=%s AND task_id=%s AND state='running'
            AND lease_owner=%s AND attempts=%s AND lease_until>clock_timestamp()
            AND deadline_at>clock_timestamp() AND cancel_requested_at IS NULL FOR UPDATE""",
        (GENERATION, identity, attempt["lease_owner"], attempt["attempts"]),
    ).fetchone():
        raise RuntimeError("Workbench generation attempt expired or cancelled")
