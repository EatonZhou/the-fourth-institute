"""Society admissions, their directory journals and the cutover share one transaction."""

import json
from datetime import timedelta, datetime, timezone

import pytest
from management_common.tasks import store
from management_portal.society_service import creation_intents as owner
from scripts.migrations import state_cutover_creation_intents as conversion


def test_existing_deadline_and_publication_survive_conversion():
    actor = "member"
    rid = "resident_00000000c011"
    intent = owner.CreationIntent(
        "create_resident_context_fork", actor, {"sample": "original"}, "cutover"
    )
    deadline = datetime.now(timezone.utc) + timedelta(hours=2)
    snapshot = {
        "resident_id": rid,
        "record": {"created_by": actor, "resident_id": rid},
        "context_prepared": True,
    }
    writer = [{"path": "projects:fixture", "kind": "directory", "ready": True}]
    with intent.db.transaction() as c:
        c.execute(f"""CREATE TABLE {conversion.source()}(operation_id text PRIMARY KEY,request jsonb NOT NULL,
                  scope_id text NOT NULL,snapshot jsonb NOT NULL,created_at timestamptz DEFAULT now())""")
        c.execute(
            f"INSERT INTO {conversion.source()}(operation_id,request,scope_id,snapshot) VALUES (%s,%s,'',%s)",
            (intent.key, json.dumps(intent.request), json.dumps(snapshot)),
        )
        c.execute(
            f"""INSERT INTO {owner.journals()}(operation_id,resource_id,actor,payload,scope_id,artifacts)
                  VALUES (%s,%s,%s,%s,'',%s)""",
            (
                owner.creation_operation_key(actor, intent.key),
                rid,
                actor,
                json.dumps(intent.request),
                json.dumps(writer),
            ),
        )
        store.enqueue(
            c,
            kind=owner.FORK_TASK,
            task_id=intent.key,
            subject=rid,
            actor=actor,
            payload={},
            deadline_at=deadline,
        )
        claim = store.claim_one(
            c,
            "before-cutover",
            owner.FORK_TASK,
            intent.key,
            owner_service="SocietyService",
            lease_seconds=90,
        )
        conversion.migrate(c.raw)
        conversion.verify(c.raw)
        conversion.migrate(c.raw)
        after = store.read_task(c, owner.FORK_TASK, intent.key)
        for field in (
            "task_id",
            "state",
            "deadline_at",
            "attempts",
            "lease_owner",
            "lease_until",
            "next_attempt_at",
        ):
            assert after[field] == claim[field]
        assert owner.read_intent(c, intent.key)["snapshot"] == snapshot
        row = c.execute(
            f"SELECT artifacts,society_checkpoint FROM {owner.journals()} WHERE resource_id=%s",
            (rid,),
        ).fetchone()
        assert row["artifacts"] == writer and row["society_checkpoint"] == {
            "context_prepared": True
        }
    with owner.resident_creation_intent(rid) as recovered:
        assert recovered.key == intent.key and recovered.request == intent.request
    with intent.open(lambda: pytest.fail("allocated a second Fork")):
        with intent.db.transaction() as c:
            intent.complete(c)
    with intent.open(lambda: pytest.fail("reallocated a completed operation")):
        assert intent.snapshot["completed"]
    conflicting = owner.CreationIntent(
        "create_resident_context_fork", actor, {"sample": "changed"}, "cutover"
    )
    with (
        pytest.raises(ValueError, match="different arguments"),
        conflicting.open(lambda: {}),
    ):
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
            conversion.verify(c.raw)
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
