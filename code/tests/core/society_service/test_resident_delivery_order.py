"""Society delivery preserves input order and wakes after commit."""

import pytest

from management_portal.society_service import publication_tasks as tasks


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
