"""Society admissions retain their allocation, request and directory journal."""

import json
from datetime import timedelta

import pytest
from management_common.tasks import store
from management_portal.society_service import creation_intents as owner


def test_reopening_fork_preserves_its_allocation_and_request():
    rid = "resident_00000000c011"
    intent = owner.CreationIntent("create_resident_context_fork", "member", {"sample": "original"}, "frozen-fork")
    record = {"created_by": "member", "resident_id": rid}
    with intent.open(lambda: {"resident_id": rid, "record": record, "context_prepared": True}):
        pass
    with owner.resident_creation_intent(rid) as recovered:
        assert recovered.key == intent.key and recovered.request == intent.request
        assert recovered.snapshot["context_prepared"] and recovered.snapshot["record"] == record
    with intent.open(lambda: pytest.fail("allocated a second Fork")):
        with intent.db.transaction() as c:
            intent.complete(c)
    with intent.open(lambda: pytest.fail("reallocated a completed operation")):
        assert intent.snapshot["completed"]
    conflicting = owner.CreationIntent("create_resident_context_fork", "member", {"sample": "changed"}, "frozen-fork")
    with pytest.raises(ValueError, match="different arguments"), conflicting.open(lambda: {}):
        pass


def test_cold_install_and_expiring_workspace_dependency(request):
    from dataclasses import replace
    from uuid import uuid4
    from management_common.runtime_configuration import (
        configuration,
        using_configuration,
    )

    from tests.support.runtime_owner_support import drop_test_database_schemas
    from management_common.portal.database import portal_database_url

    namespace = "ci_" + uuid4().hex[:12]
    url = portal_database_url()
    request.addfinalizer(lambda: drop_test_database_schemas(url, namespace))
    with using_configuration(replace(configuration(), database_namespace=namespace)):
        store.install()
        intent = owner.CreationIntent(
            "create_resident_context_fork", "test", {}, "active-expiry"
        )
        with intent.db.install_schema() as c:
            owner.initialize_society_creation_schema(c, intent.db.schema)
        rid = "resident_00000000c099"
        record = {
            "resident_id": rid,
            "created_by": "test",
            "workspace_bindings": [{"workspace_id": "workspace_00000000c099"}],
        }
        with intent.open(lambda: {"record": record, "resident_id": rid}):
            pass
        with intent.db.transaction() as c:
            c.execute(
                f"UPDATE {owner.tasks()} SET deadline_at=now(),next_attempt_at=now() WHERE kind=%s AND task_id=%s",
                (owner.FORK_TASK, intent.key),
            )
            claim = store.claim_one(
                c,
                "expire",
                owner.FORK_TASK,
                intent.key,
                owner_service="SocietyService",
                lease_seconds=90,
                expired=True,
            )
            assert claim["state"] == "expiring"
            (pending,) = owner.pending_resident_workspace_intents(c)
            assert pending["operation_id"] == intent.key
            assert (
                pending["record"]["workspace_bindings"] == record["workspace_bindings"]
            )


@pytest.mark.parametrize("has_compensation", [False, True])
def test_interruption_after_resident_preallocation(has_compensation):
    from management_common.tasks.attempts import attempt_scope
    from management_portal.resources import lifecycle_tasks

    intent = owner.CreationIntent("resident", "member", {"title":"frozen"}, "preallocation-crash")
    rid = "resident_00000000c100"
    # BaseException simulates process loss immediately after admission commits,
    # before the ordinary error disposition or directory writer can run.
    with pytest.raises(SystemExit), intent.open(lambda: {"resident_id": rid}):
        raise SystemExit
    with intent.db.transaction() as c:
        job = store.read_task(c, owner.RESIDENT_TASK, intent.key)
        assert timedelta(0) < job["deadline_at"] - job["created_at"] <= timedelta(days=1,seconds=1)
        assert any(row["operation_id"] == intent.key for row in owner.pending_resident_workspace_intents(c))
        assert not c.execute(f"SELECT 1 FROM {owner.journals()} WHERE resource_id=%s",(rid,)).fetchone()
        if has_compensation:
            progress = {"next_step":0,"steps":[{"kind":"registration_abort","actor":"member",
                        "creation_operation_id":intent.key,"record":{"resident_id":rid}}]}
            c.execute(f"""INSERT INTO {owner.tasks()}(kind,task_id,owner_service,subject,payload,progress,deadline_at)
                         VALUES ('society.registration_compensation',%s,'SocietyService',%s,'{{}}',%s,now()+interval '1 day')""",
                      (intent.key,rid,json.dumps(progress)))
        c.execute(f"UPDATE {owner.tasks()} SET deadline_at=now(), next_attempt_at=now() WHERE kind=%s AND task_id=%s",
                  (owner.RESIDENT_TASK,intent.key))
        claim = store.claim_one(c,"resource-owner",owner.RESIDENT_TASK,intent.key,owner_service="ResourceService",
                                lease_seconds=90,expired=True)
    with attempt_scope(claim):
        lifecycle_tasks.expire_creation(intent.key,claim["payload"],"deadline")
    with intent.db.read() as c:
        row = owner.read_intent(c,intent.key)
        if has_compensation:
            assert row["state"] == "succeeded" and row["allocation_owner"] == "society.registration_compensation"
            with pytest.raises(ValueError,match="compensation"), intent.open(lambda: pytest.fail("allocated again")):
                pytest.fail("replayed delegated creation")
            return
        assert row["state"] == "failed" and row["subject"] == rid
        assert "review" in row["snapshot"]["expiry_review"]
        assert not any(p["operation_id"] == intent.key for p in owner.pending_resident_workspace_intents(c))
    with pytest.raises(ValueError,match="review"), intent.open(lambda: pytest.fail("allocated again")):
        pytest.fail("replayed creation")
