"""Paper jobs keep original actors, outcomes and action IDs across the offline conversion.

:module: workflow.paper
"""

import json

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from management_common.portal.database import _database_schema, portal_database_url
from management_portal.features.paper import job_records, state_store
from scripts.migrations import unified_tasks_paper as migration


def test_historical_results_and_original_input_survive_cutover(tmp_path, monkeypatch):
    paper = _database_schema("paper")
    registry = _database_schema("resource_registry")
    resolve = migration._table
    monkeypatch.setattr(
        migration,
        "_table",
        lambda db, schema, name: (
            f'"{registry}".paper_run_fixture'
            if schema == "resource_registry"
            else resolve(db, schema, name)
        ),
    )
    task = job_records.tasks()
    with psycopg.connect(portal_database_url(), row_factory=dict_row) as db:
        for name in job_records.KINDS:
            key, columns = state_store.KINDS[name]
            db.execute(f'DROP TABLE IF EXISTS "{paper}".{name}')
            fields = ",".join(f"{k} {v}" for k, v in columns.items())
            db.execute(
                f'CREATE TABLE "{paper}".{name} ({key} text PRIMARY KEY,{fields})'
            )
        for name in ("review_jobs", "exp_jobs", "deep_read_jobs"):
            db.execute(
                f"""INSERT INTO "{paper}".{name}(job_id,paper_id,status,step,created_by,created_at,updated_at,error)
                VALUES (%s,'paper-demo','error','saving','alice','2020-02-01Z','2020-02-03Z','source error')""",
                ("old-" + name,),
            )
        db.execute(
            f"""UPDATE "{paper}".review_jobs SET review_id='review-demo',process_owner=%s""",
            (
                Jsonb(
                    {
                        "_job_execution": {
                            "stages": {
                                "review": {
                                    "receipt": {"input_message_id": "old-action"}
                                }
                            }
                        }
                    }
                ),
            ),
        )
        db.execute(f"""INSERT INTO "{paper}".collector_jobs(job_id,status,step,created_by,requested_message_id)
            VALUES ('old-collection','queued','collecting','alice','original-collection-input')""")
        db.execute(f"""ALTER TABLE "{paper}".reader_translation_tasks ADD payload jsonb, ADD requested_actor text,
            ADD status text, ADD error text, ADD lease_until timestamptz, ADD lease_token text""")
        db.execute(
            f"""INSERT INTO "{paper}".reader_translation_tasks(task_id,cache_key,publication_mode,payload,
            requested_actor,status,result) VALUES ('translation','key','legacy',%s,'alice','succeeded','译文')""",
            (Jsonb({"context": {"document": {"paper_id": "paper-demo"}}}),),
        )
        db.execute(f"""CREATE TABLE "{paper}".reader_translation_delivery(task_id text,phase text,submitted bool,
            started_at timestamptz,request jsonb)""")
        db.execute(
            f"""INSERT INTO "{paper}".reader_translation_delivery VALUES
            ('translation','deepseek',true,'2020-02-01Z',%s)""",
            (Jsonb({"actor": "alice", "execution_id": "exact-execution"}),),
        )
        path = tmp_path / "runs" / "summary-1.json"
        path.parent.mkdir()
        (tmp_path / "manifest.json").write_text(json.dumps({"paper_id": "paper-demo"}))
        path.write_text(
            json.dumps(
                {
                    "kind": "summary",
                    "paper_id": "paper-demo",
                    "job_id": "summary-1",
                    "actor": "alice",
                    "status": "done",
                    "queued_at": 1000,
                    "finished_at": 1002,
                    "summary_path": "summary.md",
                }
            )
        )
        # Isolate this fixture's directory inventory from other installed resource declarations.
        db.execute(
            f'CREATE TABLE "{registry}".paper_run_fixture(collection text,document_id text,document_json jsonb)'
        )
        db.execute(
            f"""INSERT INTO "{registry}".paper_run_fixture VALUES('paper','paper-demo',%s)""",
            (Jsonb({"directories": [{"path": str(tmp_path)}]}),),
        )
        assert migration.migrate(db) == {"jobs": 4, "translations": 1, "runs": 1}
        assert migration.migrate(db) == {"jobs": 0, "translations": 0, "runs": 0}
        row = db.execute(f"SELECT * FROM {task} WHERE kind='paper-review'").fetchone()
        assert (row["state"], row["actor"], row["subject"], row["result_ref"]) == (
            "failed",
            "alice",
            "paper-demo",
            {"review_id": "review-demo"},
        )
        assert (
            row["payload"]["handoff"]["_job_execution"]["stages"]["review"]["receipt"][
                "input_message_id"
            ]
            == "old-action"
        )
        assert (
            row["last_error"] == "source error"
            and row["created_at"].day == 1
            and row["ended_at"].day == 3
        )
        translation = db.execute(
            f"SELECT state,payload FROM {task} WHERE kind='paper-translation'"
        ).fetchone()
        assert (
            translation["state"] == "succeeded"
            and translation["payload"]["request"]["execution_id"] == "exact-execution"
        )
        assert (
            db.execute(
                f'SELECT result FROM "{paper}".reader_translation_tasks'
            ).fetchone()["result"]
            == "译文"
        )
        assert (
            db.execute(
                f'SELECT requested_message_id FROM "{paper}".collector_jobs'
            ).fetchone()["requested_message_id"]
            == "original-collection-input"
        )
        assert (
            db.execute(
                "SELECT to_regclass(%s) AS relation", (paper + ".review_jobs",)
            ).fetchone()["relation"]
            is None
        )
        assert "status" not in migration._columns(db, f'"{paper}".deep_read_jobs')
        db.commit()
        assert migration.compact_files(db) == 1
        assert migration.compact_files(db) == 0
        assert json.loads(path.read_text()) == {
            "kind": "summary",
            "job_id": "summary-1",
            "summary_path": "summary.md",
        }


def test_archive_names_legacy_generation_and_interrupted_compaction(
    tmp_path, monkeypatch
):
    from management_portal.features.paper import run_records
    from management_portal.runtime import shared_state

    paper = "paper_e36b63fe8a01"
    other = "paper_abcdef012345"
    job_id = "dirtybase-paper-assets-paper_e36b63fe8a01-a3dfef"
    # ID already issued by the offline inventory preceding this migration.
    legacy = "legacy-e4e0b63114f49b704dc4d41da932ad2f1f4c5e73ddb6c50ef0835e322dc20db7"
    paths = tmp_path / "runs"
    paths.mkdir()
    (tmp_path / "manifest.json").write_text(json.dumps({"paper_id": paper}))
    asset = {
        "paper_id": paper,
        "job_id": job_id,
        "attempt_id": "generation-1",
        "attempt": 1,
        "kind": "assets",
        "status": "done",
    }
    literal = paths / (job_id + ".json")
    literal.write_text(json.dumps(asset))
    slug = paths / "summary-old-2.json"
    slug.write_text(
        json.dumps({"job_id": "summary_old_2", "kind": "summary", "status": "done"})
    )
    reading = paths / "deep_read_old_1.json"
    reading.write_text(
        json.dumps(
            {
                "job_id": "deep-read-old-1",
                "analysis_path": "analysis.md",
                "status": "done",
                "created_by": "alice",
            }
        )
    )
    early_exp = paths / "exp-early.json"
    early_exp.write_text(json.dumps({"job_id": "exp-early", "status": "error"}))

    table = job_records.tasks()
    with psycopg.connect(portal_database_url(), row_factory=dict_row) as db:
        db.execute(
            "CREATE TEMP TABLE inventory(document_id text,collection text,document_json jsonb)"
        )
        db.execute(
            "INSERT INTO inventory VALUES(%s,'paper',%s),(%s,'paper','{}')",
            (paper, Jsonb({"directories": [{"path": str(tmp_path)}]}), other),
        )
        original = migration._table
        monkeypatch.setattr(
            migration,
            "_table",
            lambda conn, schema, name: (
                "inventory"
                if schema == "resource_registry"
                else original(conn, schema, name)
            ),
        )
        db.execute(
            f"""INSERT INTO {table}(kind,task_id,owner_service,subject,payload,deadline_at)
            VALUES ('paper-assets',%s,'Web',%s,%s,now())""",
            (
                legacy,
                paper,
                Jsonb(
                    {
                        "paper_id": paper,
                        "job_id": job_id,
                        "legacy": True,
                        "attempt_id": "generation-1",
                    }
                ),
            ),
        )

        unauthorized = paths / "summary-other.json"
        unauthorized.write_text(
            json.dumps(
                {
                    "kind": "summary",
                    "job_id": "summary-other",
                    "status": "done",
                    "paper_id": other,
                }
            )
        )
        with pytest.raises(ValueError, match="subject mismatch"):
            migration.migrate(db)
        unauthorized.unlink()
        wrong_name = paths / "different-job.json"
        literal.rename(wrong_name)
        with pytest.raises(ValueError, match="file identity mismatch"):
            migration.migrate(db)
        wrong_name.rename(literal)
        assert migration.migrate(db)["runs"] == 4
        db.commit()
        assert (
            db.execute(
                f"SELECT task_id FROM {table} WHERE kind='paper-assets'"
            ).fetchone()["task_id"]
            == legacy
        )
        assert (
            db.execute(
                f"SELECT actor FROM {table} WHERE kind='paper-deep-read'"
            ).fetchone()["actor"]
            == "alice"
        )
        assert (
            next(run_records.records(paper, "assets", job_id))["attempt_id"]
            == "generation-1"
        )
        assert migration.migrate(db)["runs"] == 0
        literal.write_text(json.dumps({**asset, "attempt": 2}))
        with pytest.raises(ValueError, match="generation mismatch"):
            migration.compact_files(db)
        literal.write_text(json.dumps(asset, indent=4))

        replace = shared_state.atomic_replace_json
        rewritten = []

        def interrupt(path, data):
            if rewritten:
                raise InterruptedError("simulated offline interruption")
            replace(path, data)
            rewritten.append(path)

        with monkeypatch.context() as patch:
            patch.setattr(shared_state, "atomic_replace_json", interrupt)
            with pytest.raises(InterruptedError):
                migration.compact_files(db)
        resumed = migration.compact_files(db)
        assert migration.compact_files(db) == 0
        assert migration.migrate(db)["runs"] == 0
        # A previous compaction call may already have rewritten the first file
        # before discovering a later bad generation.
        assert len(rewritten) == 1 and resumed == 2
        assert json.loads(literal.read_text()) == {
            "kind": "assets",
            "job_id": job_id,
            "attempt": 1,
            "attempt_id": "generation-1",
        }
        assert "status" not in json.loads(early_exp.read_text())
        assert (
            db.execute(
                f"SELECT count(*) AS n FROM {table} WHERE subject=%s", (paper,)
            ).fetchone()["n"]
            == 4
        )


def test_conflicting_historical_actor_rolls_back_table_retirement():
    paper = _database_schema("paper")
    with psycopg.connect(portal_database_url(), row_factory=dict_row) as db:
        db.execute(f"""CREATE TABLE "{paper}".review_jobs(job_id text, paper_id text,status text,created_by text,
            process_owner jsonb,review_id text, paper_title text,title text,created_at timestamptz,updated_at timestamptz,error text)""")
        db.execute(
            f"""INSERT INTO "{paper}".review_jobs(job_id,paper_id,status,created_by) VALUES ('job','p','done','alice')"""
        )
        db.execute(f"""INSERT INTO {job_records.tasks()}(kind,task_id,owner_service,actor,payload,deadline_at)
            VALUES ('paper-review','job','Web','unrelated','{{}}',now())""")
        with pytest.raises(ValueError, match="owner or subject mismatch"):
            migration.migrate(db)
        assert (
            db.execute(f'SELECT created_by FROM "{paper}".review_jobs').fetchone()[
                "created_by"
            ]
            == "alice"
        )


def test_shared_attempt_owns_paper_progress_and_terminal_result():
    from management_common.tasks.attempts import attempt_scope
    from management_common.tasks.store import read_task
    from management_portal.features.paper.job_ownership import OwnershipLost

    job = {
        "job_id": "progress",
        "paper_id": "paper-demo",
        "created_by": "reader",
        "status": "queued",
    }
    state_store.append("deep_read_jobs", job)
    with state_store.database().transaction() as db:
        attempt = job_records.claim_now(db, "paper-deep-read", "progress", 30)
    with attempt_scope(attempt):
        seen = state_store.merge(
            "deep_read_jobs",
            "progress",
            {"status": "running", "step": "reading", "progress": 10},
        )
        assert (seen["status"], seen["step"], seen["progress"]) == (
            "running",
            "reading",
            10,
        )
        state_store.merge(
            "deep_read_jobs",
            "progress",
            {
                "status": "done",
                "step": "saved",
                "progress": 100,
                "analysis_path": "analysis.md",
            },
        )
        with pytest.raises(OwnershipLost):
            state_store.merge(
                "deep_read_jobs",
                "progress",
                {"status": "error", "error": "late attempt"},
            )
    state_store.delete_paper("deep_read_jobs", "paper-demo")
    with state_store.database().read() as db:
        row = read_task(db, "paper-deep-read", "progress")
        assert (row["actor"], row["subject"], row["state"]) == (
            "reader",
            "paper-demo",
            "succeeded",
        )
        assert row["progress"] == {"step": "saved", "percent": 100}
        assert row["result_ref"] == {"analysis_path": "analysis.md"}


def test_collector_deletion_waits_for_writer_then_finishes_retention(
    tmp_path, monkeypatch
):
    from management_common.database.time import instant
    from management_common.directory.retention import RetentionStore
    from management_common.tasks.attempts import attempt_scope
    from management_portal.features.paper import collection_jobs

    monkeypatch.setattr(
        collection_jobs, "_notify_paper_projection", lambda *a, **kw: None
    )
    state_store.append(
        "collector_jobs", {"job_id": "live", "status": "queued", "created_by": "alice"}
    )
    with state_store.database().transaction() as db:
        attempt = job_records.claim_now(db, "paper-collection", "live", 30)
    RetentionStore().declare(
        tmp_path, category="background", owner_id="live", created_at=instant(1)
    )
    collection_jobs.delete_paper_collection_job({"job_id": "live"})
    assert state_store.collection_job("live")["status"] == "running"
    with attempt_scope(attempt):
        collection_jobs._set_paper_collection_job("live", {"status": "done"})
        assert state_store.collection_job("live")["status"] == "running"
        collection_jobs.cancel_task("live", {})
    assert state_store.collection_job("live")["status"] == "cancelled"
