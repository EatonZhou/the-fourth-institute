"""
:module: resource.index-search
"""
import pytest
from management_common.state import deletions
from management_common.tasks import store as tasks
from management_portal.resources import semantic_search_store as storage, semantic_search_jobs as jobs
from management_portal.resources.semantic_search_runs import SearchRunSuperseded


def test_deleted_paper_search_rejects_late_worker_and_refresh_writes():
    search = {"search_id":"search_0123456789ab","surface":"paper","created_by":"alice",
              "status":"running","progress":35,"run_generation":1}
    with storage.PAPER_SEARCHES.locked():
        storage.PAPER_SEARCHES.save(search)
    from management_portal.resources.semantic_search_storage import KIND, task_id
    with storage.database().transaction() as conn:
        claim = tasks.claim_one(conn, "paper-test", KIND, task_id(search["search_id"], 1),
                                owner_service="SocietyService", lease_seconds=60)
    assert claim
    running = jobs.search_by_id("paper", search["search_id"])
    assert (running["status"], running["progress"], running["created_by"], running["run_generation"]) == ("running", 35, "alice", 1)
    jobs.delete_search("paper", {"search_id":search["search_id"]}, "alice")
    assert jobs.search_by_id("paper",search["search_id"]) is None
    for status in ("done","error","queued"):
        with pytest.raises(SearchRunSuperseded):
            jobs.set_search("paper",search["search_id"],{"status":status})
    with storage.database().read() as conn:
        task = tasks.read_task(conn, KIND, claim["task_id"])
        assert task["cancel_requested_at"] and task["state"] == "running"
        assert deletions.get(conn,"search",search["search_id"])["deleted_by"] == "alice"
        cleanup = tasks.read_task(conn,"deletion-cleanup.society","delete-search:"+search["search_id"])
        assert cleanup["payload"]["objects"][0]["run_generation"] == 1
        assert cleanup["payload"]["steps"] == list(deletions.routes_for(("search",)))
    with pytest.raises(SearchRunSuperseded):
        storage.run_input(search["search_id"], {"run_generation": 1}, lambda: pytest.fail("deleted input rebuilt"))
    from management_portal.society_service.service_invocation_store import cleanup_invocations as handler
    handler(cleanup["payload"]["objects"],cleanup["task_id"])
    handler(cleanup["payload"]["objects"],cleanup["task_id"])
    assert jobs.search_by_id("paper",search["search_id"]) is None


def test_paper_projection_reaches_shared_publisher(monkeypatch):
    from unittest.mock import Mock
    from management_portal.notifications import bus
    from management_portal.features.paper import store
    publish = Mock()
    monkeypatch.setattr(bus._PUBLISHER,"publish",publish)
    store._notify_paper_projection("paper_fixture",fields=["summary"])
    subject,payload = publish.call_args.args
    assert subject and "summary" in payload["fields"]
