"""Resource cleanup must leave the registry available to the current index publisher."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from threading import Event
from types import SimpleNamespace

import pytest

from management_common.portal.database import portal_database
from management_common.state import deletions
from management_common.tasks import store as tasks
from management_portal.resources.registry_store import get_registry_store
from management_portal.resources.resource_index_records import ChangeSet
from management_portal.resources.service import ResourceService
from management_portal.workbench.integration.resource_index_backend import ResourceIndexService
from tests.support.resource_index_backend_test_support import _record


@pytest.mark.parametrize("expire", [False, True], ids=["live", "lost-lease"])
def test_cleanup_waiting_for_publisher_leaves_registry_available(isolated_portal_case, monkeypatch, expire):
    rid = "repo_123456789abc"
    cause = "retire-repo"
    kind = "deletion-cleanup.resource"
    with isolated_portal_case():
        registry = get_registry_store()
        db = portal_database(schema="resource_registry", max_size=1)
        types_db = portal_database(schema="resource_registry", transaction_owner="resource_types", max_size=1)
        monkeypatch.setattr(registry, "database", db)
        adapter = SimpleNamespace(name="resource_registry", resource_types=("repo",))
        index = ResourceIndexService(adapters=[adapter], start_worker=False)
        monkeypatch.setattr(index.store.resource_types.store, "database", types_db)
        pool = db._connection_pool()
        assert pool is types_db._connection_pool()
        monkeypatch.setattr(pool, "timeout", 1.0)
        index.store.apply(ChangeSet(adapter.name, upserts=(_record(rid, "repo", adapter=adapter.name),)))
        with db.transaction() as c:
            deletions.record(c, "repo", rid, cause=cause, deleted_by="owner")
            deletions.enqueue_cleanup(c, "ResourceService", cause, objects=[{"kind": "repo", "resource_id": rid}],
                                      actor="owner", subject=rid)
            job = tasks.claim_one(c, "worker", kind, cause, owner_service="ResourceService", lease_seconds=60)
        ready = Event()

        def index_provider():
            ready.set()
            return index

        service = ResourceService(index_provider=index_provider)
        with ThreadPoolExecutor(1) as executor:
            with index.adapter_layer._publish_lock:
                future = executor.submit(copy_context().run, service.cleanup_deleted_resources, cause,
                                         kind=kind, attempt=job["attempts"], actor="resource-service")
                assert ready.wait(5)
                # A publisher with upserts needs the type owner's separate transaction.
                assert "repo" in index.store.resource_types.enabled_types()
                if expire:
                    with tasks.database().transaction() as c:
                        assert tasks.finish(c, job, delay=1, error="retry")
            assert future.result(timeout=5) == {"processed": 1}
        if expire:
            assert index.store.internal_get(rid)["resource_id"] == rid
        else:
            with pytest.raises(KeyError):
                index.store.internal_get(rid)
