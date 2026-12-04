"""Review and close historical feature records from the December 4 database plan.

Inventory uses a repeatable read-only snapshot. Review and retain the inventory
before cutover. With services stopped, apply the reviewed subset using libpq's
connection environment. Rows created after review are never added by apply.
"""
import argparse
from dataclasses import dataclass
import json
from pathlib import Path

import psycopg


@dataclass(frozen=True)
class Repair:
    table: str
    key: str
    eligible: str
    changes: str
    finished: str


NO_PENDING_INPUT = """
    NOT EXISTS (SELECT FROM society.resident_mailbox m
                WHERE (m.resident_id,m.message_id)=(t.resident_id,t.message_id))
    AND NOT EXISTS (SELECT FROM society.resident_execution_work w
                    WHERE (w.resident_id,w.input_message_id)=(t.resident_id,t.message_id))
    AND NOT EXISTS (SELECT FROM society.resident_delivery_work d
                    WHERE (d.resident_id,d.message_id)=(t.resident_id,t.message_id))
"""
INPUT_ENDED = """EXISTS (SELECT FROM society.conversation_input_states i
    WHERE (i.resident_id,i.message_id)=(t.resident_id,t.message_id)
      AND i.state IN ('completed','cancelled','failed'))"""
OWNER_DELETED = """EXISTS (SELECT FROM society.residents r WHERE
    r.resident_id=t.resident_id AND r.deleted_at IS NOT NULL)"""
NO_OPEN_PATH = """NOT EXISTS (SELECT FROM society.trigger_paths p
    WHERE (p.trigger_path_id=t.trigger_path_id OR p.occurrence_id=t.event_id)
      AND p.finished_at IS NULL)"""
TERMINAL_GENERATION = "t.status IN ('completed','failed','cancelled','conflict')"

REPAIRS = {
    "workbench_generations": Repair("workbenches.generations", "id", f"""
        t.status IN ('running','submitting') AND t.created_at < '2026-10-15T00:00Z'
        AND coalesce(t.input_updated_at,t.created_at) < '2026-10-15T00:00Z'
        AND NOT coalesce(t.applied,false) AND t.pending_apply_json IS NULL
        AND t.pending_save_json IS NULL AND t.pending_page_json IS NULL
        AND {NO_PENDING_INPUT} AND {NO_OPEN_PATH}
        AND ({INPUT_ENDED} OR {OWNER_DELETED}
             OR (t.status='submitting' AND coalesce(t.message_id,'')=''
                 AND t.receipt_json IS NULL AND NOT EXISTS
                     (SELECT FROM workbenches.apps a WHERE a.id=t.workbench_id)))
        """, """status='cancelled',
                error=concat_ws(' · ',nullif(t.error,''),'历史生成已结束，当前无可继续的提交。')""",
        TERMINAL_GENERATION),
    "telegram_attachments": Repair("telepus.attachment_deliveries", "token", """
        t.channel='telegram' AND t.status='pending' AND t.telegram_message_id=''
        AND t.expires_at < '2026-10-17T00:00Z' AND t.expires_at <= now()
        """, "status='expired',updated_at=now()", "t.status IN ('expired','sent')"),
    "question_sessions": Repair("telepus.question_sessions", "session_id", f"""
        t.status='open' AND t.updated_at<'2026-11-16T00:00Z' AND {OWNER_DELETED}
        AND EXISTS (SELECT FROM society.conversation_input_states i
          WHERE (i.resident_id,i.message_id)=(t.resident_id,t.answer_message_id)
            AND i.state='completed')
        """, "status='closed',updated_at=now()", "t.status IN ('closed','answered')"),
    "session_creation": Repair("society.resident_sessions", "resident_id", """
        t.session_state='creating' AND t.session_restart_json IS NULL
        AND EXISTS (SELECT FROM society.residents r WHERE r.resident_id=t.resident_id
            AND r.deleted_at IS NULL AND r.created_at < '2026-09-27T00:00Z')
        AND NOT EXISTS (SELECT FROM society.resident_derivations d WHERE d.resident_id=t.resident_id AND (d.fork_mode IS NOT NULL OR d.source_resident_id IS NOT NULL))
        AND NOT EXISTS (SELECT FROM agent.provider_bindings b WHERE b.binding_id='resident:'||t.resident_id)
        AND NOT EXISTS (SELECT FROM society.resident_execution_work w WHERE w.resident_id=t.resident_id)
        AND NOT EXISTS (SELECT FROM society.resident_lifecycle_operations l WHERE l.resident_id=t.resident_id)
        AND NOT EXISTS (SELECT FROM society.resident_mailbox m WHERE m.resident_id=t.resident_id)
        AND NOT EXISTS (SELECT FROM agent.executions e WHERE e.agent_id=t.resident_id)
        """, "session_state='pending_create'", "t.session_state IN ('pending_create','ready','active')"),
    "deleted_session_compactions": Repair("society.resident_sessions", "resident_id", f"""
        t.context_compaction_state='pending' AND {OWNER_DELETED}
        AND NOT EXISTS (SELECT FROM society.resident_execution_work w WHERE w.resident_id=t.resident_id)
        """, "context_compaction_state=NULL", "t.context_compaction_state IS DISTINCT FROM 'pending'"),
    "deleted_resident_registrations": Repair("society.residents", "resident_id", """
        t.registration_state='resource_pending' AND t.deleted_at < '2026-10-11T00:00Z'
        AND NOT EXISTS (SELECT FROM society.resident_resource_projection_outbox o WHERE o.resident_id=t.resident_id)
        """, "registration_state='ready'", "t.deleted_at IS NOT NULL AND t.registration_state='ready'"),
    "wall_jobs": Repair("portal_wall.wall_jobs", "id", f"""
        t.status='blocked' AND t.updated_at<'2026-10-03T00:00Z' AND {OWNER_DELETED}
        AND {NO_PENDING_INPUT} AND {NO_OPEN_PATH}
        AND ({INPUT_ENDED} OR EXISTS (SELECT FROM portal_wall.wall_jobs retry
                                      WHERE retry.retry_of=t.id AND retry.status='completed'))
        """, """status=CASE WHEN EXISTS (SELECT FROM portal_wall.wall_jobs retry
                    WHERE retry.retry_of=t.id AND retry.status='completed')
                  THEN 'cancelled' ELSE 'failed' END,
                updated_at=now(),completed_at=coalesce(t.completed_at,now())""",
        "t.status IN ('cancelled','failed','completed')"),
    "distribution_runs": Repair("distribution.runs", "run_id", """
        t.state='needs_configuration' AND t.mode='full_test' AND t.updated_at<'2026-10-20T00:00Z'
        AND EXISTS (SELECT FROM distribution.stages s
                    WHERE s.run_id=t.run_id AND s.sequence=t.revision
                      AND s.stage IN ('attempt11_supervised_needs_configuration',
                                      'superseded_by_user_exclude_lenia','online_core_verified'))
        AND t.result->>'checks_passed' IS DISTINCT FROM 'true'
        """, """state='failed',revision=revision+1,updated_at=now(),
            result=t.result || jsonb_build_object('closure_reason','历史全量验收未通过，现已收尾。')""",
        "t.state IN ('succeeded','failed')"),
    "execution_acknowledgments": Repair("execution_runtime.executions", "execution_id", """
        t.status='completed' AND t.acknowledged_at IS NULL AND t.usage_accounted
        AND t.updated_at >= '2026-12-02T09:56Z' AND t.updated_at < '2026-12-02T09:57Z'
        AND t.result_json->>'status'='completed'
        AND EXISTS (SELECT FROM agent.executions a WHERE a.execution_id=t.execution_id
                    AND a.actor_ref=t.actor AND a.status='completed' AND a.finished_at IS NOT NULL)
        AND NOT EXISTS (SELECT FROM society.resident_execution_work w WHERE w.execution_id=t.execution_id)
        AND NOT EXISTS (SELECT FROM society.resident_execution_release_work w WHERE w.execution_id=t.execution_id)
        """, "request_json='{}',checkpoint_json='{}',acknowledged_at=now(),updated_at=now()",
        "t.acknowledged_at IS NOT NULL"),
    "prepared_inputs": Repair("society.resident_prepared_inputs", "message_id", f"""
        t.status='prepared' AND t.created_at < '2026-11-29T00:00Z' AND t.settled_at IS NULL
        AND {NO_PENDING_INPUT}
        AND NOT EXISTS (SELECT FROM society.conversation_input_states i WHERE i.message_id=t.message_id)
        AND NOT EXISTS (SELECT FROM permission.prepared_task_credentials c
                        WHERE c.message_id=t.message_id AND c.state IN ('active','pending'))
        AND NOT EXISTS (SELECT FROM permission.user_authorizations a
                        WHERE a.message_id=t.message_id OR a.bound_input_message_id=t.message_id)
        AND EXISTS (SELECT FROM instruction_receipts.instruction_executions f
                    WHERE f.caller=t.issuer AND f.instruction='CreateTemporaryCredential'
                      AND f.status='failed' AND f.error_json->>'code'='instruction.invalid_arguments'
                      AND f.created_at BETWEEN t.created_at AND t.created_at+interval '5 seconds')
        AND EXISTS (SELECT FROM society.instruction_executions e
                    JOIN society.conversation_input_states i
                      ON (i.resident_id,i.message_id)=(e.references_json->>'resident_id',e.references_json->>'message_id')
                    WHERE e.caller=t.issuer AND e.instruction='DeliverMessage' AND e.status='committed'
                      AND i.resident_id=t.resident_id AND i.state='completed'
                      AND e.created_at BETWEEN t.created_at AND t.created_at + interval '2 minutes')
        """, "status='cancelled',settled_at=now()", "t.status IN ('released','cancelled')"),
}


# Bind a reviewed record to its business owner even if a database administrator
# later reuses its key. Operational counters and timestamps may advance.
OWNERS = {
    "workbench_generations": ("actor", "workbench_id", "resident_id", "message_id"),
    "telegram_attachments": ("channel", "chat_id", "source_message_id", "portal_actor"),
    "question_sessions": ("resident_id", "chat_id", "answer_message_id"),
    "session_creation": ("resident_id",),
    "deleted_session_compactions": ("resident_id",),
    "deleted_resident_registrations": ("resident_id",),
    "wall_jobs": ("actor", "project", "resident_id", "message_id"),
    "distribution_runs": ("actor", "config_id", "request_hash"),
    "execution_acknowledgments": ("actor", "request_digest"),
    "prepared_inputs": ("issuer", "resident_id", "intent_identity"),
}


def reconcile(connection, manifest=None, *, apply=False):
    if apply and manifest is None:
        raise ValueError("Apply requires a reviewed inventory")
    if manifest is not None and set(manifest) != set(REPAIRS):
        raise ValueError("Inventory must contain every repair category")
    results = {}
    for name, repair in REPAIRS.items():
        table, key = repair.table, repair.key
        owner_terms = ", ".join("t." + column for column in OWNERS[name])
        owner = f"md5(jsonb_build_array({owner_terms})::text)"
        if manifest is None:
            rows = connection.execute(f"SELECT t.{key}, {owner} FROM {table} t WHERE {repair.eligible} ORDER BY 1")
            results[name] = dict(rows)
            continue
        reviewed = manifest[name]
        if not isinstance(reviewed, dict) or not all(isinstance(v, str) for v in reviewed.values()):
            raise ValueError(f"Invalid reviewed IDs for {name}")
        ids = list(reviewed)
        rows = connection.execute(
            f"SELECT t.{key}, {owner}, ({repair.eligible}) IS TRUE, ({repair.finished}) IS TRUE "
            f"FROM {table} t WHERE t.{key}=ANY(%s) ORDER BY 1" + (" FOR UPDATE OF t" if apply else ""), (ids,))
        ready, settled = [], []
        for ident, current_owner, eligible, finished in rows:
            if current_owner != reviewed[ident]:
                raise ValueError(f"{name} {ident}: ownership changed")
            if eligible:
                ready.append(ident)
            elif finished:
                settled.append(ident)
            else:
                raise ValueError(f"{name} {ident}: eligibility changed, inspect current owner state")
        missing = set(ids) - set(ready + settled)
        if missing:
            raise ValueError(f"{name}: reviewed records are missing: {sorted(missing)}")
        if apply and ready:
            updated = connection.execute(f"UPDATE {table} t SET {repair.changes} "
                f"WHERE t.{key}=ANY(%s) AND ({repair.eligible})", (ready,))
            if updated.rowcount != len(ready):
                raise RuntimeError(f"{name}: concurrent state change")
            if name == "distribution_runs":
                connection.execute("""INSERT INTO distribution.stages(run_id,sequence,stage,evidence)
                    SELECT run_id,revision,'historical_review',result FROM distribution.runs WHERE run_id=ANY(%s)""",
                    (ready,))
        results[name] = {"applied" if apply else "ready": len(ready), "already_settled": len(settled)}
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance", action="store_true", help="Read configured instance instead of libpq defaults")
    parser.add_argument("--manifest", type=Path, help="Reviewed JSON inventory of exact IDs")
    parser.add_argument("--apply", action="store_true", help="Perform repairs in one offline transaction")
    args = parser.parse_args()
    if args.apply and not args.manifest:
        parser.error("--apply requires --manifest")
    dsn = ""
    if args.instance:
        from management_common.portal.database import portal_database_url
        dsn = portal_database_url()
    manifest = json.loads(args.manifest.read_text()) if args.manifest else None
    with psycopg.connect(dsn) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE" +
                           ("" if args.apply else ", READ ONLY"))
        results = reconcile(connection, manifest, apply=args.apply)
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
