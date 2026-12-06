"""Historic Route admissions, held events and instruction review on disposable PostgreSQL."""

import os
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row

from scripts.reconcile_p62_recovery import (
    inventory,
    migrate,
    resolve,
    resolve_import,
    review,
)


def test_offline_conversion_and_manual_review():
    schema = "cutover_" + uuid4().hex
    with psycopg.connect(
        os.environ["PORTAL_POSTGRES_TEST_DSN"], row_factory=dict_row
    ) as conn:
        with conn.transaction(force_rollback=True), conn.cursor() as c:
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            c.execute(
                sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(schema))
            )
            c.execute("""
                CREATE TABLE wire_delivery_budgets(lineage_id text, wire_id text, generation bigint);
                CREATE TABLE wire_delivery_receipts(lineage_id text, wire_id text, generation bigint, status text,
                    message_id text, accepted_message_id text,reserved_at timestamptz default now());
                CREATE TABLE instruction_executions(instruction_id text primary key,instruction text,service text default 'society',
                    scope_kind text,scope_id text,caller text,entry text,request_key text, fingerprint text,status text,
                    created_at timestamptz default now(), updated_at timestamptz default now(), references_json jsonb,
                    error_json jsonb,recovery_key text);
                CREATE TABLE tasks(kind text,task_id text,state text,payload jsonb,subject text,updated_at timestamptz,
                    created_at timestamptz default now(),deadline_at timestamptz,lease_owner text,lease_until timestamptz,ended_at timestamptz,last_error text);
                CREATE TABLE lineage_program_work(lineage_id text, collection text,key text,payload jsonb);
                CREATE TABLE resident_mailbox(resident_id text,message_id text,place text);
                CREATE TABLE resident_prepared_inputs(resident_id text,message_id text,issuer text,status text);
                CREATE TABLE conversation_input_states(resident_id text,message_id text,state text);
                CREATE TABLE agent_artifacts(operation_id text PRIMARY KEY,created_at timestamptz default now(),agent_id text,content jsonb,metadata jsonb);
                INSERT INTO wire_delivery_budgets VALUES ('lid','wire',2);
                INSERT INTO wire_delivery_receipts VALUES ('lid','wire',1,'sent','msg_old','msg_old'),
                    ('lid','wire',2,'sent','msg_new','msg_new'),('lid','wire',2,'reserved','msg_check','');
                INSERT INTO instruction_executions(instruction_id,instruction,request_key,status,references_json,recovery_key)
                    VALUES ('old','DeliverMessage','lineage-delivery:msg_new','committed','{"message_id":"msg_new"}','');
                INSERT INTO instruction_executions(instruction_id,instruction,status,request_key,error_json,references_json,recovery_key)
                    VALUES ('uncertain','DeliverMessage','failed','lineage-delivery:msg_review','{"commit_state":"unknown","details":{}}','{}','');
                INSERT INTO resident_mailbox VALUES ('recipient','msg_review','pending');
                INSERT INTO lineage_program_work VALUES
                    ('lineage_bbbbbbbbbbbb','event_sources','source','{"paused":true}'),
                    ('lid','event_wires','w','{"recovery_blocked":{"instruction_id":"uncertain","requires_resolution":true,"instruction":"DeliverMessage"},"owner_recovery_checked":true}'),
                    ('lid','event_wires','old-hold','{"recovery_blocked":{"instruction":"RelayRequest","requires_resolution":true},"expires_at":""}');
                INSERT INTO tasks(kind,task_id,state,payload,subject,deadline_at) VALUES ('society.resident_terminal','late','queued',
                    '{"observer":"event","source":"source","lineage_id":"lineage_bbbbbbbbbbbb"}','resident_aaaaaaaaaaaa',now()-interval '1 day');
            """)
            assert inventory(c)["unconfirmed"] == 1
            with pytest.raises(RuntimeError, match="unconfirmed"), conn.transaction():
                migrate(c, schema, schema, "resident_aaaaaaaaaaaa", "lineage_bbbbbbbbbbbb")
            assert not c.execute(
                "SELECT 1 FROM information_schema.columns WHERE table_schema=%s AND column_name='sent_count'",
                (schema,),
            ).fetchone()
            c.execute("DELETE FROM wire_delivery_receipts WHERE status='reserved'")
            first = migrate(c, schema, schema, "resident_aaaaaaaaaaaa", "lineage_bbbbbbbbbbbb")
            assert first == {
                "imported_or_matched": 2,
                "closed_paused": ["late"],
                "deadlines": 1,
                "reopened": 1,
                "confirmed_owner_results": 0,
                "review_markers": 1,
            }
            assert (
                c.execute("SELECT sent_count FROM wire_delivery_budgets").fetchone()[
                    "sent_count"
                ]
                == 1
            )
            assert (
                c.execute(
                    "SELECT count(*) AS n FROM instruction_executions WHERE recovery_key='route:lid:wire'"
                ).fetchone()["n"]
                == 2
            )
            assert migrate(c, schema, schema, "resident_aaaaaaaaaaaa", "lineage_bbbbbbbbbbbb") == {
                "imported_or_matched": 0,
                "closed_paused": [],
                "deadlines": 0,
                "reopened": 0,
                "confirmed_owner_results": 0,
                "review_markers": 0,
            }
            (item,) = review(c, schema, schema)["unknown_receipts"]
            assert item["targets"] == [
                {"resident_id": "recipient", "evidence": "mailbox:pending"}
            ]
            assert inventory(c) == dict(
                legacy_table=False,
                history=None,
                unconfirmed=None,
                current_generation_sent=1,
                pinned_receipts=2,
            )
            assert c.execute(
                "SELECT payload ? 'recovery_blocked' AS held FROM lineage_program_work WHERE key='w'"
            ).fetchone()["held"]
            with pytest.raises(RuntimeError, match="changed"):
                resolve(c, schema, "uncertain", "2000-01-01", "committed", "review/123")
            assert (
                resolve(
                    c,
                    schema,
                    "uncertain",
                    item["updated_at"],
                    "committed",
                    "review/123",
                )["outcome"]
                == "committed"
            )
            assert (
                resolve(
                    c,
                    schema,
                    "uncertain",
                    item["updated_at"],
                    "committed",
                    "review/123",
                )["already_resolved"]
                == "uncertain"
            )
            assert not c.execute(
                "SELECT payload ? 'recovery_blocked' AS held FROM lineage_program_work WHERE key='w'"
            ).fetchone()["held"]
            assert not review(c, schema, schema)["unknown_receipts"]
            for outcome in ("committed", "not_committed"):
                identity = "segment_fork_import_" + outcome
                digest = "a" * 64
                at = c.execute(
                    """INSERT INTO agent_artifacts(operation_id,agent_id,content,metadata)
                    VALUES(%s,'agent',jsonb_build_object('state','requested','history_sha256',%s::text,
                    'backend_session_id','session'),'{"kind":"fork_history_delivery"}') RETURNING created_at""",
                    (identity, digest),
                ).fetchone()["created_at"]
                (intent,) = review(c, schema, schema)["unconfirmed_history_imports"]
                assert intent["intent_id"] == identity
                result = resolve_import(
                    c, schema, identity, at, digest, outcome, "provider/record"
                )
                assert result["outcome"] == outcome
                assert (
                    resolve_import(
                        c, schema, identity, at, digest, outcome, "provider/record"
                    )["already_reviewed"]
                    == identity
                )
                assert not review(c, schema, schema)["unconfirmed_history_imports"]


@pytest.mark.parametrize(
    "attempts,received,expected",
    [
        ([], False, "msg_notice"),
        ([("failed", "not_committed")], False, "msg_notice:2"),
        ([("committed", None), ("failed", "not_committed")], False, "msg_notice:3"),
        ([("failed", "unknown")], False, "msg_notice"),
        ([("failed", "unknown")], True, "msg_notice"),
        ([("committed", None)], True, "msg_notice"),
    ],
)
def test_family_replay_keeps_envelope_and_selects_durable_attempt(
    monkeypatch, attempts, received, expected
):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from management_portal.society_service.family import maintenance

    rows = iter(
        [
            received,
            *[{"status": status, "outcome": state} for status, state in attempts],
            None,
        ]
    )
    conn = SimpleNamespace(
        execute=lambda *args: SimpleNamespace(fetchone=lambda: next(rows))
    )
    database = SimpleNamespace(read=lambda: nullcontext(conn))
    monkeypatch.setattr(
        maintenance,
        "get_lineage_data_store",
        lambda: SimpleNamespace(database=database),
    )
    deliveries = []
    monkeypatch.setattr(
        maintenance,
        "deliver_resident_message",
        lambda **kwargs: deliveries.append(kwargs),
    )
    envelope = {"message_id": "msg_notice", "content": "duty"}
    maintenance.send({"facade": "facade"}, "target", "original", envelope)
    assert deliveries == [
        dict(
            actor="facade",
            identity={"resident_id": "target"},
            business_ref="duty/original",
            message=envelope,
            activation_policy="enqueue_and_trigger",
            idempotency_key=expected,
        )
    ]


@pytest.mark.parametrize("error_kind", ["retryable", "domain", "invalid_code", "attribute"])
def test_family_task_outcome_is_acknowledged_by_scanner(monkeypatch, error_kind):
    """值守任务可重试的失败返回延迟，领域失败结束任务并通知负责人

    ValueError、AttributeError 这类代码错误不是领域失败：交给任务扫描器记录并退避重试，不结束任务，也不通知任何人。
    """
    from types import SimpleNamespace
    from management_common.operation.errors import OperationError
    from management_common.tasks.attempts import TaskFailure, TaskRetry
    from management_portal.society_service.family import maintenance

    job = {"progress": {}, "lease_owner": "worker", "attempts": 3}
    monkeypatch.setattr(maintenance.tasks.store, "current_attempt", lambda: job)
    database = SimpleNamespace(write=lambda action: action(None))
    monkeypatch.setattr(
        maintenance,
        "get_lineage_data_store",
        lambda: SimpleNamespace(database=database),
    )
    monkeypatch.setattr(maintenance, "owns", lambda *args: True)
    monkeypatch.setattr(
        maintenance,
        "context",
        lambda *args: dict(
            facade="facade",
            lineage_id="lid",
            lineage_creator="owner",
            human_familizer_id="owner",
        ),
    )
    notices = []
    monkeypatch.setattr(
        maintenance, "create_notification", lambda *args, **kw: notices.append(kw)
    )

    def fail(*args):
        if error_kind == "retryable":
            raise OperationError(
                "owner unavailable", commit_state="not_committed", retryable=True
            )
        if error_kind == "domain":
            raise OperationError("target input is gone", code="operation.not_found",
                                 commit_state="not_committed", retryable=False)
        if error_kind == "invalid_code":
            raise ValueError("bad duty code")
        raise AttributeError("missing duty method")

    monkeypatch.setattr(maintenance, "process", fail)
    if error_kind in {"invalid_code", "attribute"}:
        with pytest.raises((ValueError, AttributeError)):
            maintenance.run("job", {"key": ["fid", "rid", "mid", "queue"]})
        assert not notices
        return
    outcome = maintenance.run("job", {"key": ["fid", "rid", "mid", "queue"]})
    if error_kind == "retryable":
        assert isinstance(outcome, TaskRetry) and outcome.delay == 8 and not notices
    else:
        assert isinstance(outcome, TaskFailure) and len(notices) == 1
        assert (
            notices[0]["recipients"] == ["owner"]
            and outcome.reason in notices[0]["message"]
        )
