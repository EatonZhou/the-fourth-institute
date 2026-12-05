"""Exercise deletion cleanup and the quiescent migration against isolated owner tables."""

from uuid import uuid4

import pytest

from management_portal.society_service import state_store
from management_portal.society_service.graph import graph_storage, paths, retirement
from management_portal.society_service.lineage import program_wire_queue
from management_common.portal.database import _database_schema
from scripts import migrate_graph_delivery_history as migration
from tests.support.lineage_program_runtime_claims_test_support import _event, lineage_id

WIRE = "wire_expired"


@pytest.fixture
def plan_183_invocations(lineage_id, monkeypatch):
    """The offline Plan 183 input predates moving invocation state into tasks."""
    schema = _database_schema("hist_" + uuid4().hex[:12])
    database = state_store.get_lineage_data_store().database
    with database.transaction() as connection:
        connection.execute(f'CREATE SCHEMA "{schema}"')
        connection.execute(f'''CREATE TABLE "{schema}".service_invocations (
            actor TEXT, surface TEXT, search_id TEXT, generation BIGINT, status TEXT,
            batches_json JSONB NOT NULL, PRIMARY KEY(actor,surface,search_id,generation))''')
        connection.execute(f'''CREATE TABLE "{schema}".service_run_fences (
            actor TEXT, surface TEXT, search_id TEXT, generation BIGINT, reason TEXT,
            PRIMARY KEY(actor,surface,search_id,generation))''')
    monkeypatch.setattr(migration, "_database_schema",
                        lambda name: schema if name == "service_invocations" else _database_schema(name))
    try:
        yield schema
    finally:
        with database.transaction() as connection:
            connection.execute(f'DROP SCHEMA "{schema}" CASCADE')


def pending(lid):
    event = _event(42)
    program_wire_queue.defer_event_for_wire(
        lid, "event_source_pending", WIRE, "cursor-42", event, policy="queue"
    )
    path = event["payload"]["trigger_path_id"]
    paths.event_settled(path, "event_source_pending", event["id"])
    return path


def test_migration_retires_only_reviewed_wires_and_is_repeatable(lineage_id, plan_183_invocations):
    database = state_store.get_lineage_data_store().database
    path = pending(lineage_id)
    with database.transaction() as c:
        c.execute(
            "INSERT INTO lineage_edges(edge_id,lineage_id,deleted_at) VALUES(%s,%s,now())",
            (WIRE, lineage_id),
        )
    with database.readonly_snapshot() as c:
        reviewed = migration.candidates(c)
        assert migration.verify(c, reviewed)
    assert [d["path_id"] for d in reviewed["deliveries"]] == [path]
    with pytest.raises(RuntimeError):
        with database.transaction() as c:
            migration.apply(c, reviewed, migration.candidates(c))
            assert not migration.candidates(c)["wires"]
            raise RuntimeError("Simulate interruption")
    assert paths.get(lineage_id, path)["status"] == "active"
    with database.transaction() as c:
        migration.apply(c, reviewed, migration.candidates(c))
        remaining = migration.candidates(c)
        assert not remaining["wires"]
        migration.apply(c, reviewed, remaining)
        assert migration.verify(c, reviewed) == []
    assert paths.get(lineage_id, path)["status"] == "cancelled"


def test_deleted_wire_recovery_preserves_live_unknown_delivery(lineage_id):
    path = pending(lineage_id)
    retirement.retire_deleted_backlog(lineage_id, {"wires": [{"id": WIRE}]})
    assert paths.get(lineage_id, path)["status"] == "active"
    database = state_store.get_lineage_data_store().database
    with database.transaction() as c:
        c.execute(
            "INSERT INTO lineage_nodes(node_id,lineage_id,node_type) VALUES('source',%s,'event_source')",
            (lineage_id,),
        )
        c.execute(
            "INSERT INTO lineage_edges(edge_id,lineage_id,edge_type,source_node_id,target_node_id) "
            "VALUES(%s,%s,'route','source','source')",
            (WIRE, lineage_id),
        )
        graph_storage.delete_missing(
            c, lineage_id, {WIRE}, set(), "2026-12-04T00:00:00Z", actor="sample_admin"
        )
    assert paths.get(lineage_id, path)["status"] == "cancelled"
    assert program_wire_queue.pending_wire_deliveries(lineage_id, WIRE) == []


@pytest.mark.parametrize("recovery_key", ["effect-awaiting-decision", ""])
def test_offline_reconciliation_preserves_manual_and_pending_evidence(lineage_id, recovery_key, monkeypatch, plan_183_invocations):
    from management_portal.society_service.graph import delivery_budget
    from management_portal.society_service.resident import conversation_stream
    from tests.support.canonical_domain_fixture import canonical_projection

    rid = "resident_83c43fe38c41"
    canonical_projection(rid, lineage_id=lineage_id)
    database = state_store.get_lineage_data_store().database
    svc = '"' + plan_183_invocations + '"'
    with database.transaction() as c:
        c.execute(
            "INSERT INTO lineage_edges(edge_id,lineage_id,edge_type,source_node_id,target_node_id) "
            "VALUES(%s,%s,'route',%s,%s)",
            (WIRE, lineage_id, rid, rid),
        )
        for mid in ("sent", "missing", "unknown"):
            delivery_budget.reserve(lineage_id, WIRE, mid, None)
        conversation_stream.get_repository().set_input_state(rid, "sent", "completed")
        c.execute(
            """INSERT INTO instruction_executions(instruction_id,instruction,scope_kind,scope_id,caller,entry,
            request_key,fingerprint,status,created_at,updated_at,references_json,error_json,recovery_key)
            VALUES('inst-uncertain','DeliverMessage','lineage',%s,'user','lineage','lineage-delivery:unknown',
              'fp','failed',now(),now(),'{}','{"commit_state":"unknown"}',%s)""",
            (lineage_id, recovery_key),
        )
        c.execute(f"""INSERT INTO {svc}.service_invocations(actor,surface,search_id,generation,status,batches_json)
            VALUES('fixture','paper','forgotten',1,'running','[{{"status":"running"}}]')""")
        c.execute(
            f"INSERT INTO {svc}.service_run_fences VALUES('fixture','paper','forgotten',1,'deleted')"
        )
    delivery_budget.reconcile(lineage_id)
    with database.transaction() as c:
        delivery_budget.reserve(lineage_id, WIRE, "offline-sent", None)
        conversation_stream.get_repository().set_input_state(rid, "offline-sent", "completed")
        assert (
            delivery_budget.reservation_outcome(c, lineage_id, WIRE, "missing")
            == "held"
        )
        outcomes = migration.candidates(c)
        assert {r["message_id"]: r["outcome"] for r in outcomes["receipts"]} == {
            "missing": "release",
            "offline-sent": "sent",
            "unknown": "held",
        }
        with monkeypatch.context() as offline:
            offline.setattr(delivery_budget, "_changed", lambda *_: pytest.fail("Offline receipt publication"))
            migration.apply(c, outcomes, outcomes)
        assert migration.verify(c, outcomes) == []
        assert [
            dict(row)
            for row in c.execute(
                "SELECT message_id,status FROM wire_delivery_receipts ORDER BY message_id"
            )
        ] == [
            {"message_id": "offline-sent", "status": "sent"},
            {"message_id": "sent", "status": "sent"},
            {"message_id": "unknown", "status": "reserved"},
        ]
        row = c.execute(
            f"SELECT status,batches_json FROM {svc}.service_invocations WHERE search_id='forgotten'"
        ).fetchone()
        assert row["status"] == "cancelled" and row["batches_json"] == [
            {"status": "running"}
        ]


def test_info_migration_only_finishes_the_reviewed_step(lineage_id, monkeypatch, tmp_path, plan_183_invocations):
    import json
    import sys

    from management_portal.society_service.lineage import path_notifications, program_polling
    from management_portal.society_service.resident import conversation_stream
    from tests.support.canonical_domain_fixture import canonical_projection

    rid = "resident_83c43fe38c41"
    canonical_projection(rid, lineage_id=lineage_id)
    store = state_store.get_lineage_data_store()
    definition = store.lineage_definition(lineage_id)
    definition["nodes"] = [{"id": rid}]
    source = "event_source_watch_info"
    definition["program"] = {"components": [{
        "id": source, "kind": "event_source",
        "config": {"event_type": "residents.all_finished", "resident_ids": [rid],
                   "trigger_path_id": "$trigger_path.id"},
    }], "wires": []}
    with store.database.transaction() as c:
        graph_storage.put(c, lineage_id, definition)
    mid = "info-for-two-paths"
    at = "2026-01-02T03:04:05+00:00"
    with monkeypatch.context() as legacy:
        legacy.setattr(paths, "_held_info", lambda *_: False)
        store.mailbox_hold_info(rid, {"message_id": mid, "content_parts": []}, held_at=at, limit=3)
        conversation_stream.get_repository().set_input_state(rid, mid, "queued", updated_at=at)
        for occurrence in ("reviewed", "added-since-preview"):
            event = dict(id=occurrence, type="manual.triggered", occurred_at=at, payload={})
            path = paths.begin_event(lineage_id, "source", event, cause_kind="instruction", cause_id="caller")
            paths.admit_resident(lineage_id, resident_id=rid, message_id=mid, trigger_path_id=path,
                                 source_wire_id=WIRE, event=event, queued_at=at)
            paths.event_settled(path, "source", occurrence)
            if occurrence == "reviewed":
                with store.database.readonly_snapshot() as c:
                    reviewed = migration.candidates(c)
                    assert len(reviewed["infos"]) == 1
    reviewed_path = reviewed["infos"][0]["trigger_path_id"]
    old_item = {"kind": "failed_path"}
    with store.database.transaction() as c:
        c.execute("UPDATE trigger_path_work SET checkpoint_json=jsonb_set(checkpoint_json,'{outbox}',%s::jsonb) "
                  "WHERE trigger_path_id=%s", (json.dumps({"failed_path": old_item}), reviewed_path))
        assert len(migration.candidates(c)["infos"]) == 2

    preview = tmp_path / "review.json"
    preview.write_text(json.dumps(reviewed))
    deliveries = []
    monkeypatch.setattr(path_notifications, "deliver", lambda *args: deliveries.append(args))
    with monkeypatch.context() as offline:
        registrations = []
        offline.setattr(migration.path_storage, "failure_notification_port", None)
        offline.setattr(store.database, "after_commit", lambda callback: registrations.append(callback))
        offline.setattr(sys, "argv", ["migration", "--apply", str(preview)])
        for _ in range(2):
            assert migration.main() is None
            assert not registrations and not deliveries
        offline.setattr(sys, "argv", ["migration", "--verify", str(preview)])
        assert migration.main() == 0

    with store.database.readonly_snapshot() as c:
        assert [r["trigger_path_id"] for r in migration.candidates(c)["infos"]] == [path]
        outbox = c.execute("SELECT checkpoint_json->'outbox' FROM trigger_path_work WHERE trigger_path_id=%s",
                           (reviewed_path,)).fetchone()[0]
    assert set(outbox) == {"failed_path", "all_finished:" + source}
    assert outbox["failed_path"] == old_item
    generated = outbox["all_finished:" + source]
    assert generated["source_contract"] and generated["resident_ids"] == [rid]
    assert generated["source_id"] == source and generated["kind"] == "all_finished"
    assert lineage_id in program_polling.recovery_lineage_ids(include_observations=False)
    path_notifications.drain_lineage(lineage_id)
    path_notifications.drain_lineage(lineage_id)
    assert deliveries == [(lineage_id, reviewed_path, v) for v in outbox.values()]
    with store.database.readonly_snapshot() as c:
        assert not c.execute("SELECT 1 FROM trigger_path_work WHERE trigger_path_id=%s", (reviewed_path,)).fetchone()
