"""Offline recovery cutover. Use a libpq service for the stopped instance."""

from __future__ import annotations

import argparse
import json

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


def require(condition, explanation):
    if not condition:
        raise RuntimeError(explanation)


def legacy_wires(c):
    if not c.execute(
        "SELECT to_regclass('wire_delivery_receipts') AS relation"
    ).fetchone()["relation"]:
        require(
            c.execute("""SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema()
            AND table_name='wire_delivery_budgets' AND column_name='sent_count'""").fetchone(),
            "Missing route count and old route receipts",
        )
        return 0
    c.execute(
        "LOCK TABLE wire_delivery_receipts, wire_delivery_budgets, instruction_executions IN EXCLUSIVE MODE"
    )
    require(
        not c.execute(
            "SELECT 1 FROM wire_delivery_receipts WHERE status<>'sent' OR accepted_message_id='' LIMIT 1"
        ).fetchone(),
        "Review unconfirmed route sends before converting the ledger",
    )
    require(
        not c.execute("""SELECT 1 FROM wire_delivery_receipts r LEFT JOIN wire_delivery_budgets b
        USING(lineage_id,wire_id) WHERE b.wire_id IS NULL OR b.generation<r.generation LIMIT 1""").fetchone(),
        "Route receipt has no corresponding budget generation",
    )
    c.execute(
        """ALTER TABLE wire_delivery_budgets ADD COLUMN sent_count BIGINT NOT NULL DEFAULT 0 CHECK(sent_count>=0)"""
    )
    c.execute("""UPDATE wire_delivery_budgets b SET sent_count=(
        SELECT count(*) FROM wire_delivery_receipts r WHERE (r.lineage_id,r.wire_id,r.generation)
        =(b.lineage_id,b.wire_id,b.generation))""")
    # Keep verified owner receipts. For past admissions without one, only the stable route
    # occurrence and accepted input ID are known. Import those facts without inventing a
    # caller, original request fingerprint or a claim that a native ISA call was observed.
    c.execute("""UPDATE instruction_executions i SET recovery_key='route:'||r.lineage_id||':'||r.wire_id
        FROM wire_delivery_receipts r WHERE i.instruction='DeliverMessage'
          AND i.request_key='lineage-delivery:'||r.message_id AND i.status='committed' AND i.recovery_key=''
          AND i.references_json->>'message_id'=r.accepted_message_id""")
    c.execute("""INSERT INTO instruction_executions(instruction_id,instruction,scope_kind,scope_id,
            caller,entry,request_key,fingerprint,status,created_at,updated_at,references_json,error_json,recovery_key)
        SELECT 'inst_lin_'||substr(md5(jsonb_build_array(r.lineage_id,r.wire_id,r.message_id)::text),1,20),
            'DeliverMessage','caller','','','migration','lineage-delivery:'||r.message_id,'','committed',
            r.reserved_at,r.reserved_at,jsonb_build_object('message_id',r.accepted_message_id),'null',
            'route:'||r.lineage_id||':'||r.wire_id FROM wire_delivery_receipts r
        WHERE NOT EXISTS (SELECT FROM instruction_executions i WHERE i.instruction='DeliverMessage'
            AND i.recovery_key='route:'||r.lineage_id||':'||r.wire_id AND i.status='committed'
            AND i.request_key='lineage-delivery:'||r.message_id AND i.references_json->>'message_id'=r.accepted_message_id)""")
    require(
        not c.execute("""SELECT 1 FROM wire_delivery_receipts r WHERE NOT EXISTS (
        SELECT FROM instruction_executions i WHERE i.instruction='DeliverMessage' AND i.status='committed'
          AND i.recovery_key='route:'||r.lineage_id||':'||r.wire_id AND i.request_key='lineage-delivery:'||r.message_id
          AND i.references_json->>'message_id'=r.accepted_message_id) LIMIT 1""").fetchone(),
        "Missing accepted target",
    )
    require(
        not c.execute("""SELECT 1 FROM wire_delivery_budgets b WHERE sent_count<>(SELECT count(*)
        FROM wire_delivery_receipts r WHERE (r.lineage_id,r.wire_id,r.generation)=(b.lineage_id,b.wire_id,b.generation)) LIMIT 1""").fetchone(),
        "Route count changed during conversion",
    )
    count = c.execute("SELECT count(*) AS n FROM wire_delivery_receipts").fetchone()[
        "n"
    ]
    c.execute("DROP TABLE wire_delivery_receipts")
    return count


def terminal_tasks(c, tasks, resident_id, lineage_id):
    relation = sql.Identifier(tasks, "tasks")
    rows = c.execute(
        sql.SQL("""SELECT t.task_id FROM {} t WHERE t.kind='society.resident_terminal'
        AND t.state IN ('queued','running','expiring') AND t.payload->>'observer'='event'
        AND t.subject=%s AND t.payload->>'lineage_id'=%s
        AND EXISTS (SELECT FROM lineage_program_work w WHERE w.lineage_id=t.payload->>'lineage_id'
            AND w.collection='event_sources' AND w.key=t.payload->>'source' AND w.payload->>'paused'='true')
        FOR UPDATE""").format(relation), (resident_id, lineage_id)
    ).fetchall()
    ids = [row["task_id"] for row in rows]
    if ids:
        c.execute(
            sql.SQL("""UPDATE {} SET state='failed',lease_owner=NULL,lease_until=NULL,ended_at=now(),
            updated_at=now(),last_error='Terminal observer was paused' WHERE kind='society.resident_terminal'
            AND task_id=ANY(%s)""").format(relation),
            (ids,),
        )
    updated = c.execute(
        sql.SQL("""UPDATE {} SET deadline_at=created_at+interval '7 days',updated_at=now()
        WHERE kind='society.resident_terminal' AND deadline_at<created_at""").format(
            relation
        )
    ).rowcount
    require(
        not c.execute(
            sql.SQL(
                """SELECT 1 FROM {} WHERE kind='society.resident_terminal' AND deadline_at<created_at LIMIT 1"""
            ).format(relation)
        ).fetchone(),
        "Terminal task deadline precedes creation",
    )
    return {"closed_paused": ids, "deadlines": updated}


def inventory(c):
    old = bool(
        c.execute(
            "SELECT to_regclass('wire_delivery_receipts') AS relation"
        ).fetchone()["relation"]
    )
    if old:
        totals = c.execute("""SELECT count(*) AS history,
            count(*) FILTER (WHERE status <> 'sent' OR accepted_message_id='') AS unconfirmed
            FROM wire_delivery_receipts""").fetchone()
        active = c.execute("""SELECT count(*) AS n FROM wire_delivery_receipts r JOIN wire_delivery_budgets b
            USING(lineage_id,wire_id,generation) WHERE r.status='sent'""").fetchone()[
            "n"
        ]
    else:
        totals = {"history": None, "unconfirmed": None}
        active = c.execute(
            "SELECT coalesce(sum(sent_count),0)::bigint AS n FROM wire_delivery_budgets"
        ).fetchone()["n"]
    protected = c.execute("""SELECT count(*) AS n FROM instruction_executions WHERE instruction='DeliverMessage'
        AND status='committed' AND recovery_key LIKE 'route:%'""").fetchone()["n"]
    return {
        "legacy_table": old,
        **totals,
        "current_generation_sent": active,
        "pinned_receipts": protected,
    }


def review(c, receipts, agent):
    rows = c.execute(
        sql.SQL("""SELECT service,instruction,instruction_id,updated_at,caller,request_key,
        references_json, error_json FROM {} WHERE status='failed' AND error_json->>'commit_state'='unknown'
        ORDER BY service,instruction_id""").format(
            sql.Identifier(receipts, "instruction_executions")
        )
    ).fetchall()
    findings = []
    for row in rows:
        refs = row["references_json"] or {}
        witness = refs.get("owner_result") or {}
        target = refs.get("recovery_target") or refs
        mid = witness.get("message_id") or target.get("message_id")
        rid = witness.get("resident_id") or target.get("resident_id")
        if row["instruction"] == "DeliverMessage" and not mid:
            key = row["request_key"] or ""
            mid = (
                key.removeprefix("lineage-delivery:")
                if key.startswith("lineage-delivery:msg_")
                else None
            )
            if key.startswith("msg_"):
                mid = key.split(":")[0]
        found = {
            "service": row["service"],
            "instruction": row["instruction"],
            "instruction_id": row["instruction_id"],
            "updated_at": row["updated_at"],
            "owner_witness": bool(witness),
            "targets_in_receipt": {
                k: v for k, v in target.items() if k.endswith("_id")
            },
            "error_code": row["error_json"].get("code"),
            "requires_resolution": True,
        }
        if mid and row["instruction"] == "DeliverMessage":
            found.update(
                message_id=mid,
                target=rid,
                targets=c.execute(
                    """
                SELECT resident_id,state AS evidence FROM conversation_input_states WHERE message_id=%s
                UNION ALL SELECT resident_id,'mailbox:'||place FROM resident_mailbox WHERE message_id=%s
                UNION ALL SELECT resident_id,'prepared:'||status FROM resident_prepared_inputs
                    WHERE message_id=%s AND issuer=%s""",
                    (mid, mid, mid, row["caller"]),
                ).fetchall(),
            )
        findings.append(found)
    imports = c.execute(
        sql.SQL("""SELECT a.operation_id AS intent_id,a.created_at,a.agent_id, a.content->>'backend_session_id' AS session_id,
        a.content->>'backend_route_id' AS route_id, a.content->>'history_sha256' AS history_sha256,
        b.operation_id AS matching_ack FROM {} a LEFT JOIN {} b
          ON b.operation_id=replace(a.operation_id,'segment_fork_import_','segment_fork_import_ack_')
          AND (b.agent_id,b.content->>'backend_session_id',b.content->>'history_sha256')
             =(a.agent_id,a.content->>'backend_session_id',a.content->>'history_sha256')
        WHERE a.metadata->>'kind'='fork_history_delivery' AND a.content->>'state' IN ('requested','resolution_required') AND a.operation_id NOT LIKE 'segment_fork_import_review_%'
          AND b.operation_id IS NULL ORDER BY a.operation_id""").format(
            sql.Identifier(agent, "agent_artifacts"),
            sql.Identifier(agent, "agent_artifacts"),
        )
    ).fetchall()
    return {"unknown_receipts": findings, "unconfirmed_history_imports": imports}


def resolve(c, receipts, instruction_id, expected, outcome, evidence):
    relation = sql.Identifier(receipts, "instruction_executions")
    row = c.execute(
        sql.SQL("SELECT * FROM {} WHERE instruction_id=%s FOR UPDATE").format(relation),
        (instruction_id,),
    ).fetchone()
    require(row is not None, "Unknown instruction ID")
    prior = row["error_json"] or {}
    details = prior.get("details") or {}
    if (
        details.get("review_evidence") == evidence
        and details.get("review_outcome") == outcome
    ):
        return {"already_resolved": instruction_id}
    require(
        row["status"] == "failed" and prior.get("commit_state") == "unknown",
        "Receipt is no longer unresolved",
    )
    require(
        c.execute(
            "SELECT %s::timestamptz=%s AS same", (expected, row["updated_at"])
        ).fetchone()["same"],
        "Receipt changed since inspection",
    )
    require(
        not (
            outcome == "not_committed"
            and (row["references_json"] or {}).get("owner_result")
        ),
        "An owner completion witness conflicts with that disposition",
    )
    # Preserve the original failure. An operator can confirm a side effect without
    # reproducing its return value. A replay then reports the known commit state.
    details.update(
        requires_resolution=False,
        review_evidence=evidence,
        review_outcome=outcome,
        reviewed_by=c.execute("SELECT session_user AS who").fetchone()["who"],
    )
    details.pop("domain_committed", None)
    details.pop("retryable", None)
    error = {**prior, "commit_state": outcome, "retryable": False, "details": details}
    c.execute(
        sql.SQL(
            "UPDATE {} SET error_json=%s,updated_at=now() WHERE instruction_id=%s"
        ).format(relation),
        (Jsonb(error), instruction_id),
    )
    # Replay the saved, settled receipt to retire an associated Route hold.
    c.execute(
        """UPDATE lineage_program_work SET payload=(payload-'recovery_blocked'-'retry_at'-'dispatch_token'-'dispatch_started_at')
        || '{"expires_at":""}'::jsonb WHERE collection='event_wires' AND payload#>>'{recovery_blocked,instruction_id}'=%s
        AND coalesce(payload#>>'{recovery_blocked,activation_key}','')=''""",
        (instruction_id,),
    )
    return {"reviewed": instruction_id, "outcome": outcome}


def resolve_import(c, agent, identity, expected, digest, outcome, evidence):
    """Consume a human-verified provider disposition without calling the provider."""
    import hashlib

    require(
        identity.startswith("segment_fork_import_")
        and not identity.startswith("segment_fork_import_ack_"),
        "Expected a history import intent ID",
    )
    require(
        len(digest) == 64 and all(ch in "0123456789abcdef" for ch in digest),
        "Invalid history digest",
    )
    table = sql.Identifier(agent, "agent_artifacts")
    ack = identity.replace("segment_fork_import_", "segment_fork_import_ack_", 1)
    # Include the observed timestamp so a later attempt with the same content
    # cannot be cleared by resubmitting an older disposition.
    instant = c.execute("SELECT %s::timestamptz AS at", (expected,)).fetchone()["at"]
    token = hashlib.sha256(
        f"{identity}/{instant.timestamp()}/{digest}".encode()
    ).hexdigest()[:32]
    target = ack if outcome == "committed" else "segment_fork_import_review_" + token
    prior = c.execute(
        sql.SQL(
            "SELECT metadata,content FROM {} WHERE operation_id=%s FOR UPDATE"
        ).format(table),
        (target,),
    ).fetchone()
    if prior:
        require(
            (prior["metadata"] or {}).get("review_token") == token
            and prior["metadata"].get("review_evidence") == evidence
            and prior["content"].get("history_sha256") == digest,
            "History disposition conflicts with existing evidence",
        )
        return {"already_reviewed": identity}
    row = c.execute(
        sql.SQL("SELECT * FROM {} WHERE operation_id=%s FOR UPDATE").format(table),
        (identity,),
    ).fetchone()
    require(
        row
        and row["created_at"] == instant
        and row["content"].get("history_sha256") == digest
        and row["metadata"].get("kind") == "fork_history_delivery"
        and row["content"].get("state") in ("requested", "resolution_required"),
        "Intent changed since inspection",
    )
    require(
        not c.execute(
            sql.SQL("SELECT 1 FROM {} WHERE operation_id=%s").format(table), (ack,)
        ).fetchone(),
        "A provider acknowledgement already exists",
    )
    reviewer = c.execute("SELECT session_user AS who").fetchone()["who"]
    c.execute(
        sql.SQL("""
        INSERT INTO {table} SELECT (jsonb_populate_record(NULL::{table},to_jsonb(a)||jsonb_build_object(
            'operation_id',%s::text,'metadata',a.metadata||%s::jsonb,
            'content',a.content||%s::jsonb))).* FROM {table} a WHERE operation_id=%s
    """).format(table=table),
        (
            target,
            Jsonb(
                {
                    "review_token": token,
                    "review_outcome": outcome,
                    "review_evidence": evidence,
                    "reviewed_by": reviewer,
                }
            ),
            Jsonb(
                {
                    "state": "acknowledged"
                    if outcome == "committed"
                    else "reviewed_not_committed"
                }
            ),
            identity,
        ),
    )
    if outcome == "not_committed":
        require(
            c.execute(
                sql.SQL(
                    "DELETE FROM {} WHERE operation_id=%s AND created_at=%s"
                ).format(table),
                (identity, instant),
            ).rowcount
            == 1,
            "Intent moved during review",
        )
    return {"intent_id": identity, "outcome": outcome, "evidence_record": target}


def migrate(c, receipts, tasks, resident_id, lineage_id):
    old = c.execute("SELECT to_regclass('wire_delivery_receipts') AS name").fetchone()[
        "name"
    ]
    summary = {"imported_or_matched": legacy_wires(c), **terminal_tasks(c, tasks, resident_id, lineage_id)}
    # Each pending event occupies its own row. Offer pre-upgrade holds once
    # to their two registered recovery handlers. Already reviewed holds stay held.
    summary["reopened"] = c.execute(
        """UPDATE lineage_program_work SET payload=(payload-'recovery_blocked'-'retry_at')
        || '{"expires_at":""}'::jsonb WHERE collection='event_wires' AND NOT payload ? 'owner_recovery_checked'
        AND payload#>>'{recovery_blocked,requires_resolution}'='true'
        AND payload#>>'{recovery_blocked,instruction}' IN ('RelayRequest','DeliverMessage')
        AND %s""",
        (bool(old),),
    ).rowcount
    c.execute("""UPDATE lineage_program_work SET payload=payload-'owner_recovery_checked'
        WHERE collection='event_wires' AND payload ? 'owner_recovery_checked'""")
    ledger = sql.Identifier(receipts, "instruction_executions")
    # A finished owner result was bound to this exact instruction by its owner.
    # ForkResident additionally checks registration readiness through its live owner.
    summary["confirmed_owner_results"] = c.execute(
        sql.SQL("""UPDATE {} SET status='committed',updated_at=now(),
        error_json='null',references_json=references_json->'owner_result' WHERE status='failed'
        AND error_json->>'commit_state'='unknown' AND instruction<>'ForkResident'
        AND jsonb_typeof(references_json->'owner_result')='object'""").format(ledger)
    ).rowcount
    summary["review_markers"] = c.execute(
        sql.SQL("""UPDATE {} SET error_json=jsonb_set(error_json,'{{details}}',
        coalesce(nullif(error_json->'details','null'::jsonb),'{{}}'::jsonb)||'{{"requires_resolution":true}}'::jsonb)
        WHERE status='failed' AND error_json->>'commit_state'='unknown'
          AND error_json#>>'{{details,requires_resolution}}' IS DISTINCT FROM 'true'""").format(
            ledger
        )
    ).rowcount
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--service",
        required=True,
        help="libpq service, authenticated as the maintenance operator",
    )
    parser.add_argument("--society", default="society")
    parser.add_argument("--receipts", default="instruction_receipts")
    parser.add_argument("--tasks", default="business_tasks")
    parser.add_argument("--agent", default="agent")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("inspect")
    migration = commands.add_parser("migrate")
    migration.add_argument("--resident", required=True, help="Reviewed terminal observer Resident ID")
    migration.add_argument("--lineage", required=True, help="Lineage of that observer")
    manual = commands.add_parser("resolve")
    manual.add_argument("instruction_id")
    manual.add_argument("--observed-at", required=True)
    manual.add_argument(
        "--outcome", choices=["not_committed", "committed"], required=True
    )
    manual.add_argument(
        "--evidence", required=True, help="Reference to verified owner evidence"
    )
    history = commands.add_parser("resolve-import")
    history.add_argument("intent_id")
    history.add_argument("--observed-at", required=True)
    history.add_argument("--digest", required=True)
    history.add_argument(
        "--outcome", choices=["not_committed", "committed"], required=True
    )
    history.add_argument(
        "--evidence",
        required=True,
        help="Verified provider-side evidence for this exact batch",
    )
    args = parser.parse_args()
    with (
        psycopg.connect(service=args.service, row_factory=dict_row) as conn,
        conn.cursor() as c,
    ):
        c.execute(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
            + (" READ ONLY" if args.command == "inspect" else "")
        )
        c.execute(
            sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(args.society))
        )
        if args.command == "inspect":
            result = {"wire": inventory(c), **review(c, args.receipts, args.agent)}
        elif args.command == "migrate":
            result = migrate(c, args.receipts, args.tasks, args.resident, args.lineage)
        elif args.command == "resolve-import":
            require(args.evidence.strip(), "Provide provider evidence")
            result = resolve_import(
                c,
                args.agent,
                args.intent_id,
                args.observed_at,
                args.digest,
                args.outcome,
                args.evidence,
            )
        else:
            require(args.evidence.strip(), "Provide an evidence reference")
            result = resolve(
                c,
                args.receipts,
                args.instruction_id,
                args.observed_at,
                args.outcome,
                args.evidence,
            )
    print(json.dumps(result, default=str, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
