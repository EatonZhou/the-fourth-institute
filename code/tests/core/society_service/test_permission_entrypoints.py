"""
:module: platform.core

:feature: workbench
"""
from tests.support.permission_entrypoints_test_support import APP, LINEAGE, R, checkpoint_entries
from management_portal.society_service.resident import lineage as resident_lineage
from management_portal.society_service.resident import conversation_projection_domain as resident_conversation_projection_domain
from management_portal.society_service.resident import directory_domain as resident_directory_domain
from management_portal.society_service.resident import runtime_domain as resident_runtime_domain
from management_portal.society_service.resident import workspace_domain as resident_workspace_domain
import hashlib
from unittest import mock

import pytest

from management_portal import resources
from management_portal.resources.service import ResourceService
from management_portal.workbench import native, service, studio
from management_portal.workbench.store import ProjectionError
from tests.support.permission_test_support import Fact, installed_permission_store, permissions


D = "article_111111111111"





@pytest.mark.parametrize("resource_type,identifier", [
    ("project", "new-project"), ("experiment", "experiment_111111111111"),
])
def test_a_resource_registration_notifies_the_index_without_account_lookups(resource_type, identifier):
    """资源登记不查询账户记录且通知索引登记结果"""
    access = mock.Mock()
    index = mock.Mock()
    registry = ResourceService(index_provider=index)
    registry.register_mutation_provider(resource_type, register=lambda payload, **context: {
        "resource_id": identifier, **payload,
    }, register_contract={
        'type': 'object',
        'properties': {'title': {'type': 'string'},
                       'project_ids': {'type': 'array', 'items': {'type': 'string'}}},
        'required': ['title', 'project_ids'], 'additionalProperties': False,
    })
    result = registry.register(resource_type, {"title": "New resource", "project_ids": ["Fixture"]}, actor="bob")
    assert result["resource_id"] == identifier
    index.project_registered.assert_called_once_with(resource_type, result)
    assert access.mock_calls == []




def test_workbench_job_uses_persisted_resource_and_keeps_author(checkpoint_entries, permissions):
    """工作台任务保留原作者和所属工作台，提交结果要求当前 Resident 具有写权限"""
    fixture = checkpoint_entries
    store = fixture.store
    job = {"id": "generation", "workbench_id": APP, "resident_id": R, "status": "running",
           "base_revision": fixture.app["revision"]}
    store.job(job["id"], "alice", job)
    assert store.job(job["id"], "bob")["created_by"] == "alice"
    other = "resident_222222222222"
    # Mirror the persisted binding. An unbound workbench is public by default.
    permissions.place(Fact("project", "Team"), Fact("lineage", LINEAGE, {"project": "Team"}),
                      Fact("workbench", APP, {"lineage": LINEAGE}))
    permissions.grant(R, APP, "@write")
    permissions.grant(other, APP, "@read")
    assert store.authorized(fixture.app, R, "manage")
    assert not store.authorized(fixture.app, other, "manage")
    page = {"job_id": job["id"], "base_revision": job["base_revision"], "html": "<h1>新页面</h1>"}
    with pytest.raises(PermissionError, match="无权修改"):
        service.ProjectionService(store).save_generation_result(APP, page, other)
    assert store.get(APP, other)["revision"] == job["base_revision"]
    assert store.resident_job(job["id"], R)["status"] == "running"
    saved = store.job(job["id"], "bob", {**job, "status": "completed", "created_by": "bob"})
    assert saved["created_by"] == "alice"
    with pytest.raises(ProjectionError, match="所属工作台"):
        store.job(job["id"], "bob", {**job, "workbench_id": D})
    assert store.resident_job(job["id"], R)["created_by"] == "alice"

