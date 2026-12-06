"""Exercise domain receipts and recovery counters through the common task store."""
import pytest

from management_common.tasks import store
from management_common.tasks.attempts import attempt_scope
from management_portal.resources import lifecycle_tasks
from management_portal.society_service import background_tasks as jobs
from management_portal.society_service.family import maintenance, maintenance_store as duties


def test_archive_preserves_both_generation_proofs(isolated_portal_case):
    document = dict(operation_id="op", resource_id="Original", actor="creator", completed=True,
                    aborted=False, created_at="2026-12-04T00:00:00Z")
    with isolated_portal_case(), store.database().transaction() as conn:
        archive = lifecycle_tasks.archive_completed_creation
        archive(conn, document, deletion_cause="delete")
        archive(conn, document, deletion_cause="delete")
        for changes, cause, keep in [
            ({}, "other", True), ({}, None, True), ({}, "delete", False),
            ({"resource_id": "Replacement"}, "delete", True),
            ({"artifacts": []}, "delete", True), ({"actor": "other"}, "delete", True),
        ]:
            with pytest.raises(ValueError, match="original task"):
                archive(conn, {**document, **changes}, deletion_cause=cause, keep_document=keep)
        assert lifecycle_tasks.retired_project_creation(conn, "Original", "delete") == document
        assert lifecycle_tasks.retired_project_creation(conn, "Original", "other") is None

        writer = {"token": "d" * 32, "process": {"pid": 37}, "ended": True}
        artifact = {"path": "project", "writer": writer}
        created = {**document, "resource_id": "WithWriter", "operation_id": "with-writer",
                   "artifacts": [artifact]}
        archive(conn, created, deletion_cause="deleted")
        archive(conn, created, deletion_cause="deleted")
        retained = lifecycle_tasks.retired_project_creation(conn, "WithWriter", "deleted")
        assert retained["artifacts"] == [{"path": "project", "writer": {
            "generation": "d" * 32, "process": {"pid": 37}, "ended": True}}]
        assert writer["token"] == "d" * 32
        writer["ended"] = False
        with pytest.raises(ValueError, match="verified end"):
            archive(conn, created, deletion_cause="deleted")
        writer["ended"] = True
        created = {**created, "operation_id": "with-credential", "resource_id": "WithCredential"}
        artifact["access_token"] = "value"
        with pytest.raises(ValueError, match="credentials"):
            archive(conn, created, deletion_cause="deleted")
        assert lifecycle_tasks.retired_project_creation(conn, "WithCredential", "deleted") is None


def test_recovery_run_and_wake_share_progress(isolated_portal_case, monkeypatch):
    key = ("family", "resident", "message", "recovery")
    with isolated_portal_case():
        with store.database().transaction() as conn:
            identifier = jobs.admit(conn, jobs.DUTY, key, {"frozen_notice": None})
            jobs.admit(conn, jobs.NOTICE, key[:1], {"resident_id": key[1], "message_id": key[2],
                                                   "attempt": 2, "notice_id": "notice"})
            job = store.claim_one(conn, "owner", jobs.DUTY, identifier,
                                  owner_service="SocietyService", lease_seconds=90)
        monkeypatch.setattr(maintenance, "process", lambda database, item: "requested")
        with attempt_scope(job):
            maintenance.run(identifier, job["payload"])
        with store.database().transaction() as conn:
            row = jobs.current(conn, jobs.DUTY, key)
            assert row["state"] == "queued" and row["progress"]["recovery_notices"] == 2
            assert "attempts" not in row["payload"]
            assert "status" not in row["payload"]
            duties.wake(conn, key, first=True)
            assert jobs.current(conn, jobs.DUTY, key)["next_attempt_at"] == row["next_attempt_at"]
            duties.wake(conn, key)
            assert jobs.current(conn, jobs.DUTY, key)["next_attempt_at"] < row["next_attempt_at"]


def test_removal_freezes_one_cascade_and_preserves_cleanup_identity(isolated_portal_case):
    from management_common.state import deletions
    from management_portal.resources.directory.registrations import record_removal

    cause = "remove-family"
    rid = "resident_00000000d011"
    kind = "deletion-cleanup.society"
    with isolated_portal_case(), deletions.operation("SocietyService", cause):
        with store.database().transaction() as conn:
            record_removal(conn, "family", "family_00000000d010", actor="owner")
            record_removal(conn, "resident", rid, actor="owner", cleanup={"release_binding": {"actor": "owner"}})
        with store.database().transaction() as conn:
            before = store.read_task(conn, kind, cause)
            assert before["actor"] == "owner"
            items = before["payload"]["objects"]
            assert [item["resource_id"] for item in items] == ["family_00000000d010", rid]
            assert items[1]["cleanup"] == {"release_binding": {"actor": "owner"}}
            assert sorted(before["payload"]["routes"]) == before["payload"]["steps"]
            record_removal(conn, "resident", rid, actor="owner")
        with pytest.raises(ValueError), store.database().transaction() as conn:
            record_removal(conn, "resident", "resident_00000000d012", actor="owner")
        with store.database().read() as conn:
            assert not deletions.get(conn, "resident", "resident_00000000d012")
            assert store.read_task(conn, kind, cause)["payload"] == before["payload"]


def test_creation_replay_cannot_bind_an_unproven_actor(isolated_portal_case):
    from management_portal.society_service.creation_intents import CreationIntent, read_intent

    with isolated_portal_case():
        intent = CreationIntent("resident", "creator", {"payload": {}}, "operation")
        with intent.open(lambda: {"resident_id": "resident_00000000d011", "lineage_id": "lineage_00000000d010"}):
            pass
        with intent.db.transaction() as conn:
            store.record(conn, "resource-creation", intent.key, values={"actor": ""}, remove={"payload": [("journal_id",)]})
        with pytest.raises(ValueError, match="no confirmed allocation"):
            with intent.open(lambda: pytest.fail("unexpected allocation")):
                pytest.fail("unexpected replay")
        with intent.db.read() as conn:
            row = read_intent(conn, intent.key)
            assert row["actor"] == "" and row["journal_id"] is None
