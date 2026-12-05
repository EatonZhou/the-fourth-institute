"""Freeze Society creation admissions after Society's historical dispositions."""

import json

from psycopg.rows import dict_row
from management_common.portal.database import _database_schema
from management_common.tasks.kinds import declaration
from management_portal.resources.creation import creation_operation_key
from management_portal.society_service import creation_intents as intents


def source():
    return f'"{_database_schema("directory_lifecycle")}".society_creation_intents'


def _move(cur, row):
    key, snapshot = row["operation_id"], row["snapshot"]
    kind = intents.task_kind(key)
    rid = intents.subject(snapshot)
    record = snapshot.get("record") or {}
    if record.get("resident_id") and record["resident_id"] != rid:
        raise ValueError(f"Conflicting allocation: {key}")
    job = cur.execute(
        f"SELECT * FROM {intents.tasks()} WHERE kind=%s AND task_id=%s FOR UPDATE",
        (kind, key),
    ).fetchone()
    journal = (
        cur.execute(
            f"SELECT actor,operation_id,scope_id FROM {intents.journals()} WHERE resource_id=%s",
            (rid,),
        ).fetchone()
        if rid
        else None
    )
    actor = (
        (job or {}).get("actor")
        or (journal or {}).get("actor")
        or record.get("created_by")
        or (snapshot.get("lineage") or {}).get("created_by")
        or row["request"].get("actor")
        or ""
    )
    journal_id = creation_operation_key(actor, key) if actor else None
    if journal and (journal["operation_id"], journal["scope_id"]) != (
        journal_id,
        row["scope_id"],
    ):
        raise ValueError(f"Directory journal ownership mismatch: {key}")
    if job and (job["subject"] not in ("", rid) or job["payload"]):
        raise ValueError(f"Creation task has conflicting frozen facts: {key}")
    allocation = {k: v for k, v in snapshot.items() if k in intents.FROZEN_FIELDS}
    checkpoint = {k: v for k, v in snapshot.items() if k not in allocation}
    facts = json.dumps(
        dict(
            society_creation=True,
            request=row["request"],
            allocation=allocation,
            scope_id=row["scope_id"],
            journal_id=journal_id,
        )
    )
    if journal:
        cur.execute(
            f"UPDATE {intents.journals()} SET society_checkpoint=%s::jsonb WHERE operation_id=%s",
            (json.dumps(checkpoint), journal_id),
        )
    terminal = bool(
        snapshot.get("completed")
        or snapshot.get("cancellation")
        or snapshot.get("expiry_review")
    )
    progress = json.dumps(
        {"society_checkpoint": checkpoint}
        if checkpoint and not terminal and not journal
        else {}
    )
    result = json.dumps({"society_checkpoint": checkpoint} if terminal else {})
    if job:
        cur.execute(
            f"""UPDATE {intents.tasks()} SET payload=%s::jsonb,subject=%s,progress=progress||%s::jsonb,
            result_ref=result_ref||%s::jsonb WHERE kind=%s AND task_id=%s""",
            (facts, rid, progress, result, kind, key),
        )
        after = cur.execute(
            f"SELECT * FROM {intents.tasks()} WHERE kind=%s AND task_id=%s", (kind, key)
        ).fetchone()
        if any(
            after[k] != v
            for k, v in job.items()
            if k not in {"payload", "subject", "progress", "result_ref"}
        ):
            raise ValueError(f"Existing creation attempt changed: {key}")
    else:
        # No previous deadline owner. Use the original admission time and the declared business lifetime.
        state = (
            "succeeded"
            if snapshot.get("completed")
            else "cancelled"
            if snapshot.get("cancellation")
            else "failed"
            if snapshot.get("expiry_review")
            else "queued"
        )
        cur.execute(
            f"""INSERT INTO {intents.tasks()}(kind,task_id,subject,actor,payload,progress,result_ref,
                owner_service,created_at,updated_at,deadline_at,next_attempt_at,state,ended_at)
                VALUES (%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s,%s,%s,%s,%s,%s,CASE WHEN %s THEN transaction_timestamp() END)""",
            (
                kind,
                key,
                rid,
                actor,
                facts,
                progress,
                result,
                declaration(kind).owner_service,
                row["created_at"],
                row["created_at"],
                row["created_at"] + declaration(kind).lifetime,
                row["created_at"] + declaration(kind).lifetime,
                state,
                terminal,
            ),
        )


def migrate(conn):
    with conn.cursor(row_factory=dict_row) as cur:
        if not cur.execute("SELECT to_regclass(%s) AS r", (source(),)).fetchone()["r"]:
            return
        cur.execute(f"LOCK TABLE {source()} IN ACCESS EXCLUSIVE MODE")
        cur.execute(
            f"ALTER TABLE {intents.journals()} ADD COLUMN IF NOT EXISTS society_checkpoint jsonb"
        )
        from .state_cutover_society import _HISTORICAL_FORK_KEYS

        # These keys have already been adjudicated by Society. Do not recreate a missing task.
        if cur.execute(
            f"""SELECT 1 FROM {source()} i LEFT JOIN {intents.tasks()} t
                ON t.task_id=i.operation_id AND t.kind=%s WHERE i.operation_id=ANY(%s)
                AND (t.state IS DISTINCT FROM 'failed' OR NOT i.snapshot ? 'expiry_review') LIMIT 1""",
            (intents.FORK_TASK, list(_HISTORICAL_FORK_KEYS)),
        ).fetchone():
            raise ValueError(
                "Run Society historical Fork disposition before intent conversion"
            )
        for row in cur.execute(
            f"SELECT * FROM {source()} ORDER BY operation_id"
        ).fetchall():
            _move(cur, row)
        if cur.execute(f"""SELECT 1 FROM (SELECT operation_id,request,scope_id,snapshot FROM {source()}
            EXCEPT SELECT operation_id,request,scope_id,snapshot FROM ({intents.intent_rows()}) mapped) missing LIMIT 1""").fetchone():
            raise ValueError("Society creation replay differs from source")
        cur.execute(f"DROP TABLE {source()}")


def verify(conn):
    with conn.cursor(row_factory=dict_row) as cur:
        if cur.execute("SELECT to_regclass(%s) AS r", (source(),)).fetchone()["r"]:
            raise ValueError("Legacy Society creation intents remain")
        if cur.execute(f"""SELECT 1 FROM ({intents.intent_rows()}) i WHERE request IS NULL OR scope_id IS NULL
            OR snapshot IS NULL OR subject IS DISTINCT FROM coalesce(snapshot->>'resident_id',
                snapshot#>>'{{record,resident_id}}',snapshot->>'lineage_id','') LIMIT 1""").fetchone():
            raise ValueError("Incomplete Society creation task")
        from .state_cutover_society import _HISTORICAL_FORK_KEYS

        if cur.execute(
            f"""SELECT 1 FROM {intents.tasks()} t WHERE kind=%s AND task_id=ANY(%s)
                AND (state<>'failed' OR ended_at IS NULL OR NOT payload ? 'society_creation') LIMIT 1""",
            (intents.FORK_TASK, list(_HISTORICAL_FORK_KEYS)),
        ).fetchone():
            raise ValueError("Historical Fork lost its terminal disposition")
