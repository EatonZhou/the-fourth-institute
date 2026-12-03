"""Offline plan-312 migration. Call migrate() with the integrator's PostgreSQL connection.

Pass the actual schema names (before or after the Society rename). No commits
are made outside the caller's transaction. Fresh uninitialized stores are
installed by their ordinary owners. Roll back on inconsistent source data.
"""
import json
import re

from management_portal.execution.agent_data.execution_facts import KINDS
from management_portal.execution.unattributed_usage import SESSION_ACTIVITY_SECONDS


# Exact incident set from the read-only preflight. Other open work is not part of this repair.
HISTORICAL_PREPARATIONS = (
    "execution-fb9de2e669d7cee1f5f4295a", "execution-97d1e22b95631ed60808908c",
    "execution-ffa45441945bd411e56bc1c6", "execution-b775f2bd65b072ac0341bdd5",
    "execution-214f4b8f96074d50fe563d08", "execution-e23462165acd39e7229ea3da",
)


def _schema(name):
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", name):
        raise ValueError("Invalid PostgreSQL schema")
    return '"' + name + '"'


def _exists(db, table):
    return db.execute("SELECT to_regclass(%s) IS NOT NULL AS present", (table,)).fetchone()["present"]


def _move_receipts(db, agent):
    receipts = f"{agent}.agent_operations"
    executions = f"{agent}.executions"
    for kind in (*KINDS, "input_retry_member"):
        # A fully migrated archive can be imported again with compact position keys.
        # Add the owner column for legacy layouts before checking for source rows.
        member = kind == "input_retry_member"
        target = f"{agent}.execution_inputs" if member else executions
        db.execute(f"ALTER TABLE {target} ADD COLUMN IF NOT EXISTS {kind} jsonb")
        if not db.execute(f"SELECT 1 FROM {receipts} WHERE kind=%s LIMIT 1", (kind,)).fetchone():
            continue
        match = "e.execution_id=t.execution_id AND e.agent_id=o.agent_id"
        if member:
            match += """ AND t.message_id=o.data_json->>'input_message_id'
                         AND t.execution_id=o.data_json->>'execution_id'
                         AND o.operation_id=o.kind || ':' || t.execution_id || ':' || t.message_id"""
        elif kind == "input_accepted":
            match += """ AND e.execution_id=o.data_json->>'evidence_execution_id'
                         AND e.provider_session_ref=o.session_ref"""
        else:
            match += " AND o.operation_id=o.kind || ':' || t.execution_id"
        envelope = "jsonb_build_object('data',o.data_json,'at',o.created_at)"
        db.execute(f"""UPDATE {target} t SET {kind}={envelope} FROM {receipts} o,{executions} e
                       WHERE o.kind=%s AND {match} AND t.{kind} IS NULL""", (kind,))
        if kind == "input_accepted":
            # Older acceptances also occupied trace positions. These were never
            # chat messages. Retain the original sequence and ordinal as evidence.
            db.execute(f"""WITH placed AS (
                SELECT o.data_json->>'evidence_execution_id' AS identity,
                    jsonb_agg(jsonb_build_object('sequence_id',p.sequence_id,'ordinal',p.ordinal)
                              ORDER BY p.sequence_id,p.ordinal) AS positions
                FROM {agent}.operation_positions p JOIN {receipts} o USING(operation_id)
                WHERE o.kind='input_accepted' GROUP BY 1)
                UPDATE {executions} e SET input_accepted=e.input_accepted ||
                    jsonb_build_object('historical_positions',placed.positions)
                FROM placed WHERE e.execution_id=placed.identity AND e.input_accepted IS NOT NULL
                  AND (NOT e.input_accepted ? 'historical_positions'
                       OR e.input_accepted->'historical_positions'=placed.positions)""")
            db.execute(f"""DELETE FROM {agent}.operation_positions p USING {receipts} o,{executions} e
                WHERE p.operation_id=o.operation_id AND o.kind='input_accepted'
                  AND e.execution_id=o.data_json->>'evidence_execution_id'
                  AND (e.input_accepted->'historical_positions') @>
                      jsonb_build_array(jsonb_build_object('sequence_id',p.sequence_id,'ordinal',p.ordinal))""")
        db.execute(f"""DELETE FROM {receipts} o USING {target} t,{executions} e
                       WHERE o.kind=%s AND {match} AND t.{kind}->'data'=o.data_json
                       AND (t.{kind}->>'at')::timestamptz=o.created_at""", (kind,))
        if db.execute(f"SELECT 1 FROM {receipts} WHERE kind=%s LIMIT 1", (kind,)).fetchone():
            raise ValueError(f"Conflicting or orphaned {kind} receipt")
    db.execute(f"""CREATE UNIQUE INDEX IF NOT EXISTS executions_accepted_session_idx
                   ON {executions}(provider_session_ref,agent_id) WHERE input_accepted IS NOT NULL""")


def _runtime(db, runtime):
    work = f"{runtime}.executions"
    capacity = f"{runtime}.capacity_settings"
    meta = f"{runtime}.execution_store_meta"
    for field in ("limit_value", "updated_at", "updated_by"):
        db.execute(f"ALTER TABLE {capacity} ALTER COLUMN {field} DROP NOT NULL")
    # The old Python writer accepted non-finite numbers in provider samples.
    for row in db.execute(f"SELECT key,value FROM {meta} WHERE starts_with(key,'quota:')").fetchall():
        canonical = json.dumps(json.loads(row["value"], parse_constant=lambda _: None), allow_nan=False)
        db.execute(f"UPDATE {meta} SET value=%s WHERE key=%s", (canonical,row["key"]))
    for field in ("request_digest", "started", "provider_event", "quota", "quota_threshold", "quota_credits"):
        account = field.startswith("quota")
        target, key = (capacity, "capacity_key") if account else (work, "execution_id")
        typ = "text" if field == "request_digest" else "jsonb"
        db.execute(f"ALTER TABLE {target} ADD COLUMN IF NOT EXISTS {field} {typ}")
        prefix = field + ":"
        if account:
            # A quota-only row retains the catalog's dynamic concurrency and
            # dispatch defaults. Preserve even currently unregistered routes.
            db.execute(f"""INSERT INTO {capacity}(capacity_key)
                           SELECT substr(key,%s) FROM {meta} WHERE starts_with(key,%s)
                           ON CONFLICT(capacity_key) DO NOTHING""", (len(prefix)+1, prefix))
        # PostgreSQL may evaluate a cast before checking a join predicate.
        # Guard casts inside CASE because unrelated keys contain plain text.
        value = f"CASE WHEN starts_with(m.key,%s) THEN m.value::{typ} END"
        match = f"m.key=%s || t.{key}"
        db.execute(f"""UPDATE {target} t SET {field}={value} FROM {meta} m
                       WHERE {match} AND t.{field} IS NULL""", (prefix,prefix))
        db.execute(f"""DELETE FROM {meta} m USING {target} t
                       WHERE {match} AND t.{field}={value}""", (prefix,prefix))
        if db.execute(f"SELECT 1 FROM {meta} WHERE starts_with(key,%s) LIMIT 1", (prefix,)).fetchone():
            raise ValueError(f"Conflicting or orphaned {field} metadata")
    db.execute(f"DELETE FROM {meta} WHERE starts_with(key,'quota_threshold_exempt:')")
    db.execute(f"""DELETE FROM {meta} WHERE CASE WHEN starts_with(key,'self_started_usage:') THEN value::timestamptz END < now() - %s * interval '1 second'""", (SESSION_ACTIVITY_SECONDS,))
    if db.execute("SELECT to_regprocedure(%s) IS NOT NULL AS present",
                  (runtime + ".notify_scheduler_change()",)).fetchone()["present"]:
        db.execute(f"""CREATE OR REPLACE TRIGGER capacity_settings_scheduler_change
                        AFTER INSERT OR UPDATE OR DELETE ON {capacity}
                        FOR EACH ROW EXECUTE FUNCTION {runtime}.notify_scheduler_change()""")
    for field in ("cancel_requested", "usage_accounted"):
        typ = db.execute("""SELECT atttypid::regtype::text AS typ FROM pg_attribute
                            WHERE attrelid=%s::regclass AND attname=%s""", (work, field)).fetchone()["typ"]
        if typ == "boolean":
            continue
        if typ not in ("bigint", "smallint", "integer") or db.execute(
            f"SELECT 1 FROM {work} WHERE {field} IS NULL OR {field} NOT IN (0,1) LIMIT 1"
        ).fetchone():
            raise ValueError(f"Unexpected values/type for {field}")
        db.execute(f"""ALTER TABLE {work} ALTER COLUMN {field} DROP DEFAULT,
                       ALTER COLUMN {field} TYPE boolean USING ({field}=1),
                       ALTER COLUMN {field} SET DEFAULT false""")


def migrate(connection, *, agent_schema="agent", runtime_schema="execution_runtime", society_schema="society",
            preparation_cutoff="2026-12-03T18:23:04Z", preparation_ids=HISTORICAL_PREPARATIONS):
    """Migrate a stopped instance. Return the IDs of historical preparations actually closed."""
    a, r, s = map(_schema, (agent_schema, runtime_schema, society_schema))
    raw = getattr(connection, "raw", connection)
    with raw.transaction():
        connection.execute("SET LOCAL lock_timeout='5s'")
        has_agent = _exists(connection, a + ".executions")
        has_runtime = _exists(connection, r + ".executions")
        if has_runtime:
            _runtime(connection, r)
        if not has_agent:
            return []
        connection.execute(f"""ALTER TABLE {a}.executions ADD COLUMN IF NOT EXISTS model text,
                               ADD COLUMN IF NOT EXISTS reasoning_effort text, ADD COLUMN IF NOT EXISTS error text""")
        _move_receipts(connection, a)
        if has_runtime:
            connection.execute(f"""UPDATE {a}.executions e SET
                model=coalesce(e.model,nullif(w.request_json#>>'{{runtime_options,model}}','')),
                reasoning_effort=coalesce(e.reasoning_effort,nullif(w.request_json#>>'{{runtime_options,reasoning_effort}}','')),
                error=coalesce(e.error,CASE WHEN e.status IN ('failed','cancelled') AND w.status=e.status THEN nullif(w.error,'') END)
                FROM {r}.executions w WHERE w.execution_id=e.execution_id
                  AND ((e.model IS NULL AND nullif(w.request_json#>>'{{runtime_options,model}}','') IS NOT NULL)
                    OR (e.reasoning_effort IS NULL AND nullif(w.request_json#>>'{{runtime_options,reasoning_effort}}','') IS NOT NULL)
                    OR (e.error IS NULL AND e.status IN ('failed','cancelled') AND w.status=e.status AND nullif(w.error,'') IS NOT NULL))""")
        connection.execute(f"""UPDATE {a}.executions SET
            model=coalesce(model,nullif(execution_completion->'data'->>'requested_model',''),nullif(usage_json->>'model','')),
            reasoning_effort=coalesce(reasoning_effort,nullif(usage_json->>'reasoning_effort',''))
            WHERE (model IS NULL AND coalesce(nullif(execution_completion->'data'->>'requested_model',''),nullif(usage_json->>'model','')) IS NOT NULL)
               OR (reasoning_effort IS NULL AND nullif(usage_json->>'reasoning_effort','') IS NOT NULL)""")
        if not has_runtime or not _exists(connection, s + ".resident_execution_work"):
            if connection.execute(f"SELECT 1 FROM {a}.executions WHERE status='preparing' LIMIT 1").fetchone():
                raise ValueError("Cannot verify preparation owners without runtime and Society stores")
            return []
        # Only the six reviewed identities. Preserve owner rows for ordinary
        # cancellation finalization (input receipts, notices, and queue advance).
        candidates = connection.execute(f"""SELECT e.execution_id,w.resident_id FROM {a}.executions e
            LEFT JOIN {s}.resident_execution_work w ON w.execution_id=e.execution_id
            LEFT JOIN {s}.resident_execution_configuration c ON c.resident_id=w.resident_id
            WHERE e.execution_id=ANY(%s) AND e.status='preparing' AND e.created_at<=%s
              AND e.started_at IS NULL AND e.finished_at IS NULL AND nullif(e.provider_session_ref,'') IS NULL
              AND e.execution_submission IS NULL
              AND (w.execution_id IS NULL OR (w.resident_id=e.agent_id AND c.backend_route_id=''
                AND coalesce(c.execution_settings_json->>'backend_role','') IN ('','default')
                AND NOT w.progress_json ?| ARRAY['submitted_at','dispatched_at','finished_at','outcome','continuation_id']
                AND NOT w.preparation_json ? 'execution_request'
                AND (w.progress_json->>'updated_at')::timestamptz<=%s))
              AND NOT EXISTS (SELECT 1 FROM {r}.executions live WHERE live.execution_id=e.execution_id)
              AND NOT EXISTS (SELECT 1 FROM {s}.resident_execution_release_work release WHERE release.execution_id=e.execution_id)
            ORDER BY e.execution_id FOR UPDATE OF e""", (list(preparation_ids),preparation_cutoff,preparation_cutoff)).fetchall()
        ids = [row["execution_id"] for row in candidates]
        if ids:
            connection.execute(f"""UPDATE {s}.resident_execution_work SET progress_json=progress_json ||
                jsonb_build_object('stop_requested_at',now(),'stop_requested_by','execution_layout_migration'),
                revision=nextval(%s::regclass) WHERE execution_id=ANY(%s)""",
                (s + ".resident_execution_revision",ids))
            connection.execute(f"""UPDATE {a}.executions SET status='cancelled',finished_at=now(),
                error='Reservation cancelled before scheduler admission' WHERE execution_id=ANY(%s)""", (ids,))
        return ids
