"""Isolated upgrade from Resident discovery and saved-search queues to Society tasks."""

from datetime import datetime, timezone
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from management_common.portal.database import _database_schema, portal_database_url
from management_common.tasks.schema import install_schema
from management_portal.society_service.resident_context import tasks as work
from management_portal.resources import semantic_search_storage as searches
from scripts.migrations import unified_tasks_context as migration


def test_claim_input_and_terminal_history_survive_offline_cutover(monkeypatch):
    root = "ctx_" + uuid4().hex[:8]
    schema = lambda name: _database_schema(root + "_" + name)
    monkeypatch.setattr(migration, "_database_schema", schema)
    import management_common.tasks.schema as task_schema

    monkeypatch.setattr(task_schema, "schema", lambda: schema("business_tasks"))
    now = datetime.now(timezone.utc)
    with psycopg.connect(portal_database_url(), row_factory=dict_row) as connection:
        # Roll back the fixture's entire isolated schema at the end.
        with connection.transaction(force_rollback=True):
            for name in ("business_tasks", "resident_context", "semantic_search"):
                connection.execute(f"CREATE SCHEMA {schema(name)}")
            install_schema(connection)
            ctx, search = schema("resident_context"), schema("semantic_search")
            connection.execute(f"""CREATE TABLE {ctx}.summary_jobs(resident_id text PRIMARY KEY,
                status text,mode text,reason text,attempts bigint,created_at timestamptz,updated_at timestamptz,
                available_at timestamptz,last_error text,failed_source text,evidence_json jsonb,
                claimed_by text,claim_id text,lease_until timestamptz)""")
            connection.execute(
                f"""INSERT INTO {ctx}.summary_jobs VALUES('r','claimed','full','test',3,
                %s,%s,%s,'','','{{"source":{{}}}}','holder','claim',now()+interval '1 hour')""",
                (now, now, now),
            )
            connection.execute(f"""CREATE TABLE {ctx}.embedding_jobs AS SELECT resident_id,'failed'::text AS status,
                reason,attempts,created_at,updated_at,available_at,'model error'::text AS last_error FROM {ctx}.summary_jobs""")
            connection.execute(f"""CREATE TABLE {search}.jobs(search_id text PRIMARY KEY,surface text,status text,
                deleted boolean,created_by text,created_at timestamptz,updated_at timestamptz,refreshed_at timestamptz,
                run_generation bigint,error text,step text,progress bigint,batch_count bigint,
                completed_batch_count bigint,observation_pending boolean);
                CREATE TABLE {search}.run_inputs(search_id text PRIMARY KEY,input_json jsonb)""")
            connection.execute(
                f"""INSERT INTO {search}.jobs VALUES ('s','paper','done',false,'alice',%s,%s,
                NULL,4,'','done',100,2,2,false)""",
                (now, now),
            )
            frozen = {
                "identity": {
                    "search_id": "s",
                    "surface": "paper",
                    "run_generation": 4,
                    "created_by": "alice",
                },
                "catalog": [{"paper_id": "p"}],
            }
            connection.execute(
                f"INSERT INTO {search}.run_inputs VALUES (%s,%s)", ("s", Jsonb(frozen))
            )
            connection.execute(f"UPDATE {search}.jobs SET created_by='another-user'")
            with pytest.raises(ValueError, match="identity mismatch"):
                migration.migrate(connection)
            assert (
                connection.execute(
                    f"SELECT claim_id FROM {ctx}.summary_jobs"
                ).fetchone()["claim_id"]
                == "claim"
            )
            connection.execute(f"UPDATE {search}.jobs SET created_by='alice'")
            assert migration.migrate(connection) == {
                work.SUMMARY: 1,
                work.EMBEDDING: 1,
                searches.KIND: 1,
            }
            assert migration.migrate(connection) == {searches.KIND: 0}
            rows = {
                r["kind"]: r
                for r in connection.execute(
                    f"SELECT * FROM {schema('business_tasks')}.tasks"
                )
            }
            assert len(rows) == 3
            claim = rows[work.SUMMARY]
            assert (
                claim["state"],
                claim["attempts"],
                claim["lease_owner"],
                claim["progress"]["claim_id"],
            ) == ("running", 3, "holder", "claim")
            assert claim["payload"]["evidence"] == {"source": {}}
            embedding = rows[work.EMBEDDING]
            assert (
                embedding["state"],
                embedding["ended_at"],
                embedding["last_error"],
            ) == ("failed", now, "model error")
            saved = rows[searches.KIND]
            assert (
                saved["task_id"],
                saved["actor"],
                saved["state"],
                saved["created_at"],
            ) == ("s:4", "alice", "succeeded", now)
            assert saved["payload"]["input"] == frozen and saved["result_ref"] == {
                "search_id": "s"
            }
            assert (
                connection.execute(
                    f"SELECT current_task_id FROM {search}.jobs"
                ).fetchone()["current_task_id"]
                == "s:4"
            )
            for table in (
                ctx + ".summary_jobs",
                ctx + ".embedding_jobs",
                search + ".run_inputs",
            ):
                assert (
                    connection.execute(
                        "SELECT to_regclass(%s) AS t", (table,)
                    ).fetchone()["t"]
                    is None
                )


def test_current_holder_can_extend_unexpired_claim(context):
    from tests.support.resident_context_test_support import prepare_due, WRITER

    context.sync_catalog()
    prepare_due(context, limit=1)
    (claim,) = context.claim_summary_jobs(WRITER, limit=1)["jobs"]
    with pytest.raises(PermissionError):
        context.renew_summary_claims("different-resident", [claim["claim_id"]])
    (renewed,) = context.renew_summary_claims(WRITER, [claim["claim_id"]])["renewed"]
    assert renewed["lease_until"] >= claim["lease_until"]
    assert (
        context.store.claimed_job(claim["claim_id"], WRITER)["resident_id"]
        == claim["resident_id"]
    )


from tests.support.resident_context_test_support import context as context


def test_disabled_embeddings_leave_no_queue_and_enabling_recovers_changed_fingerprint(
    context, monkeypatch
):
    from tests.support.resident_context_test_support import A, process_one_embedding

    context.source.records = context.source.records[:1]
    monkeypatch.setattr(
        type(context), "embeddings_available", property(lambda self: False)
    )
    context.sync_catalog()
    context.store.write_work_summary(A, A, {"current_focus": "first"}, [], {})
    assert context.store.enqueue_embedding_backfill() == 0
    with context.store.read() as c:
        assert work.latest(c, work.EMBEDDING, A) is None
    monkeypatch.setattr(
        type(context), "embeddings_available", property(lambda self: True)
    )
    assert context.store.enqueue_embedding_backfill() == 1
    assert process_one_embedding(context)["result"] == "embedded"
    assert context.store.enqueue_embedding_backfill() == 0
    with context.store.transaction() as c:
        c.execute(
            "UPDATE resident_embeddings SET source_fingerprint='old' WHERE resident_id=%s",
            (A,),
        )
    assert context.store.enqueue_embedding_backfill() == 1
    with context.store.read() as c:
        rows = c.execute(
            f"SELECT state FROM {work.table()} WHERE kind=%s ORDER BY created_at",
            (work.EMBEDDING,),
        ).fetchall()
    assert [row["state"] for row in rows] == ["succeeded", "queued"]
