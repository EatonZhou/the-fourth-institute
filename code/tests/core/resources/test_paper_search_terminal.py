"""
:module: resource.index-search
"""
from unittest import mock

import pytest

from management_common.tasks import store as tasks
from management_portal.resources import semantic_search_jobs, semantic_search_store
from management_portal.resources.semantic_search_runs import SearchRunSuperseded
from management_portal.resources.semantic_search_storage import KIND, task_id
from management_portal.society_service.runtime import shared_search_adapter


def test_deleted_paper_search_rejects_late_worker_and_refresh_writes(subtests, isolated_portal_case):
    """已删除论文检索拒绝迟到工作者与刷新状态写入"""
    for late_status in ["done", "error", "queued"]:
        with subtests.test(late_status=late_status), isolated_portal_case():
            search = {
                "search_id": "search_0123456789ab", "surface": "paper", "created_by": "alice",
                "status": "queued", "run_generation": 1, "progress": 35,
            }
            store = semantic_search_store.PAPER_SEARCHES
            with store.locked():
                store.write([search])
            with semantic_search_store.database().transaction() as connection:
                claim = tasks.claim_one(
                    connection, "paper-test", KIND, task_id(search["search_id"], 1),
                    owner_service="SocietyService", lease_seconds=60,
                )
            assert claim is not None
            running = semantic_search_jobs.search_by_id("paper", search["search_id"])
            assert running["status"] == "running"
            assert running["progress"] == 35
            assert running["created_by"] == "alice"
            assert running["run_generation"] == 1
            with (
                mock.patch.object(semantic_search_jobs, "publish_local_projection_change"),
                mock.patch.object(shared_search_adapter, "cancel_run") as cancel_run,
            ):
                semantic_search_jobs.delete_search("paper", {"search_id": search["search_id"]}, "alice")
                cancel_run.assert_called_once_with(running, deleted=True)
                deleted = semantic_search_jobs.search_by_id("paper", search["search_id"])
                result = semantic_search_jobs.set_search("paper", search["search_id"], {"status": late_status, "progress": 88})
                assert result == deleted
                assert semantic_search_jobs.search_by_id("paper", search["search_id"]) == deleted
                assert deleted["status"] == "deleted"
                assert deleted["progress"] == 100
                with semantic_search_store.database().read() as conn:
                    task = tasks.read_task(conn, KIND, claim["task_id"])
                    assert task["cancel_requested_at"] and task["state"] == "running"
                with pytest.raises(SearchRunSuperseded):
                    semantic_search_jobs.set_search("paper", search["search_id"], {"status": late_status},
                                                    expected_generation=1)
                with pytest.raises(SearchRunSuperseded):
                    semantic_search_store.run_input(search["search_id"], {"run_generation": 1},
                                                    lambda: pytest.fail("deleted search rebuilt its input"))
