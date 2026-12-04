"""Offline Society queue conversion on the isolated PostgreSQL instance."""

import pytest
from psycopg import connect
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from management_common.portal.database import _database_schema, portal_database_url
from management_portal.society_service import publication_tasks as tasks
from scripts.migrations.unified_tasks_society import migrate


def test_atomic_upgrade_preserves_active_lease_history_order_and_action_ids():
    society = '"' + _database_schema("society") + '"'
    rid = "resident_000000000011"
    with connect(portal_database_url(), row_factory=dict_row) as c:
        c.execute(f"SET LOCAL search_path TO {society}")
        c.execute(
            "CREATE TABLE resident_terminal_outbox(task_id text PRIMARY KEY,fact jsonb,last_error text,failure text)"
        )
        c.execute(
            "CREATE TABLE society_followups(task_id text PRIMARY KEY,operation text,facts jsonb,failure text)"
        )
        c.execute(
            "CREATE TABLE resident_execution_release_work(execution_id text PRIMARY KEY,resident_id text,actor text)"
        )
        c.execute(
            "CREATE TABLE resident_delivery_work(resident_id text,message_id text,revision bigint,terminal_pending boolean)"
        )
        c.execute("""CREATE TABLE resident_resource_projection_outbox(resident_id text,revision bigint,payload_json jsonb,
                  enqueued_at timestamptz,attempt_count bigint,available_at timestamptz,lease_token text,
                  lease_until timestamptz,last_error text)""")
        c.execute("INSERT INTO resident_execution_release_work VALUES ('x',%s,'user')", (rid,))
        c.execute(
            "INSERT INTO resident_delivery_work VALUES (%s,'m2',20,true),(%s,'m1',19,false)", (rid, rid)
        )
        c.execute(
            """INSERT INTO resident_resource_projection_outbox
                  VALUES (%s,100000,%s,'2026-01-01',3,'2026-01-04','old-worker',now()+interval '60 seconds','offline')""",
            (rid, Jsonb({"resident_id": rid, "title": "publication"})),
        )
        fact = {"observer": "resource_changes", "execution_id": "x", "fact": {"resident_id": rid}}
        c.execute("INSERT INTO resident_terminal_outbox VALUES ('t',%s,'pending',NULL)", (Jsonb(fact),))
        c.execute(
            "INSERT INTO society_followups VALUES ('f','retitle',%s,'deadline')",
            (Jsonb({"resident_id": rid, "notice_id": "m", "notice_recipient": rid}),),
        )
        for key in ("f", "old-ack"):
            tasks.store.enqueue(c, kind="society.followup", task_id=key, payload={})
        with pytest.raises(ValueError, match="Missing or conflicting"):
            migrate(c)
        assert c.execute("SELECT count(*) AS n FROM resident_terminal_outbox").fetchone()["n"] == 1
        tasks.store.enqueue(c, kind="society.resident_terminal", task_id="t", payload={})
        result = migrate(c)
        assert sum(result.values()) == 6 and len(result) == 5
        assert migrate(c) == {}
        for name in result:
            assert c.execute("SELECT to_regclass(%s) AS t", (name,)).fetchone()["t"] is None
        assert tasks.store.read_task(c, "society.resident_terminal", "t")["payload"] == fact
        followup = tasks.store.read_task(c, "society.followup", "f")
        assert followup["last_error"] == "deadline" and followup["state"] == "failed"
        assert followup["result_ref"] == {"notice_id": "m", "notice_recipient": rid}
        assert tasks.store.read_task(c, "society.followup", "old-ack")["state"] == "succeeded"
        assert not tasks.stage(c, "society.followup", "old-ack", {"restaged": True}, rid)
        projection = tasks.store.read_task(c, tasks.PROJECTION, f"{rid}:100000")
        assert projection["attempts"] == 3 and projection["lease_owner"] == "old-worker"
        assert projection["created_at"].year == 2026 and projection["last_error"] == "offline"
        assert c.execute("SELECT nextval('resident_execution_revision') AS n").fetchone()["n"] > 100000
        assert tasks.store.read_task(c, tasks.RELEASE, "x")["actor"] == "user"
        jobs = tasks.store.list_tasks(c, kind=tasks.DELIVERY, subject=rid)
        assert [r["payload"]["message_id"] for r in reversed(jobs)] == ["m1", "m2"]
        assert jobs[0]["payload"]["terminal_pending"]


def test_delivery_wakes_only_after_commit_and_preserves_resident_order(monkeypatch):
    from management_portal.society_service.resident import delivery_storage
    from management_portal.society_service.state_store import get_lineage_data_store

    db = get_lineage_data_store().database
    rid = "resident_000000000012"
    observed = []

    def committed(kind, key):
        with tasks.store.database().read() as c:
            row = tasks.store.read_task(c, kind, key)
            observed.append((key, row["payload"]["revision"]))

    monkeypatch.setattr(tasks.business_tasks, "advance", committed)
    with pytest.raises(RuntimeError, match="rollback"):
        with db.transaction() as c:
            delivery_storage.stage(c, rid, "m", 1, True)
            assert observed == []
            raise RuntimeError("rollback")
    with db.transaction() as c:
        delivery_storage.stage(c, rid, "m", 2, True)
        assert observed == []
    first = f"{rid}:2:m"
    assert observed == [(first, 2)]
    with db.transaction() as c:
        delivery_storage.stage(c, rid, "m", 3)
        delivery_storage.stage(c, rid, "another", 4)
    latest, following = f"{rid}:3:m", f"{rid}:4:another"
    with db.transaction() as c:
        prior = tasks.store.read_task(c, tasks.DELIVERY, first)
        assert prior["task_id"] == latest and prior["payload"]["terminal_pending"]

        def claim(key):
            return tasks.store.claim_one(
                c, "worker", tasks.DELIVERY, key, owner_service="SocietyService", lease_seconds=60
            )

        assert claim(following) is None
        job = claim(latest)
        assert job and tasks.store.finish(c, job)
        assert claim(following)["task_id"] == following
