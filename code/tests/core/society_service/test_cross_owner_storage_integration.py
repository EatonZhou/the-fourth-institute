"""
:module: lineage.service
"""
from tests.support.cross_owner_storage_test_support import ACTOR, CONTENT, CONTENT_ID, PROJECT, install_resolvers, owners
from management_portal.society_service import business_fact_views
from management_portal.society_service.lineage.state_domains import definition_projection
import hashlib
import json
from tests.support.database_test_support import connect
from copy import deepcopy

import pytest
import yaml

import knowledge_board_lan.knowledge_backend as knowledge_backend
import knowledge_board_lan.knowledge_details as knowledge_details
import knowledge_board_lan.knowledge_source as knowledge_source
from management_portal.workbench.integration import resource_index_backend
from management_portal.execution.contracts import ExecutionRequest
from management_portal.execution.scheduler.service import Scheduler
from management_portal.society_service import domain_ports, resource_client, state_store; from management_portal.society_service.lineage import state as lineage_state; from management_portal.society_service.resident import catalog as resident_catalog, domain_common as resident_domain_common, record_domain as resident_record_domain
from tests.support.runtime_owner_support import reset_lineage_data_store
from management_portal.society_service.lineage import aggregate as lineage_aggregate
from management_portal.permission_system.access.portal_access_control import PortalAccessStore
from management_portal.resources import ResourceService
from management_portal.resources.collaboration_registry import CollaborationDescriptorStore
from management_portal.resources.registration import ResourceRegistrationStore


POINT = "decision_1b2bdf5c33d6#5029ad110047c56e"


def attach_and_submit(owners):
    path = owners.project_root / "knowledge_base" / "concept"
    domain_ports.resident_domain_port.add_resident_reference_workspace(
        owners.resident_id, workspace_path=str(path), actor=ACTOR,
    )
    binding = next(item for item in resident_record_domain.find_resident(owners.resident_id)["workspace_bindings"] if item["path"] == str(path))
    body, request, receipt = submit_bound_resource(owners, binding)
    return binding, body, request, receipt


def submit_bound_resource(owners, binding, *, resource_actor=ACTOR):
    record = domain_ports.resource_port.get(CONTENT_ID, actor=resource_actor)
    assert record["resource_id"] == CONTENT_ID
    body, content_type, metadata = owners.resource.read_content(
        CONTENT_ID, actor=resource_actor
    )
    request = ExecutionRequest.new(
        actor=ACTOR, agent_id=owners.resident_id, correlation_id=owners.lineage_id,
        prompt=body.decode(), service_type="chat_completion", provider="fixture-provider", operation="generate",
        metadata={"resource_id": CONTENT_ID, "workspace_id": binding["workspace_id"], "project_id": PROJECT},
    )
    receipt = domain_ports.execution_port.service().submit(request)
    return body, request, receipt


def execution_count(owners):
    with connect(owners.scheduler) as connection:
        return connection.execute("SELECT COUNT(*) FROM executions").fetchone()[0]


def reopen_resident_catalog(owners):
    return resident_catalog.ResidentCatalog(
        owners.root / "lineages",
        state_store.LineageDataStore(),
    )


def assert_separate_owners(owners, binding, body, request):
    aggregate = lineage_aggregate.read_lineage_state(owners.lineage_id)
    serialized = json.dumps(aggregate, ensure_ascii=False)
    assert CONTENT not in serialized
    assert "PROJECT_REGISTRY_ONLY_176" not in serialized
    assert request.execution_id not in json.dumps(definition_projection(aggregate), ensure_ascii=False)
    node = next(node for node in aggregate["nodes"] if node["id"] == owners.resident_id)
    # Submitting a stateless Resource read to Execution does not admit a Resident input.
    assert node["status"] == "idle" and not node.get("last_execution")
    assert "workspace_bindings" not in serialized
    assert CONTENT.encode() in body
    assert owners.content_path.read_bytes() == body
    assert any(item["id"] == PROJECT for item in yaml.safe_load(owners.registry.read_text())["projects"])
    assert "memberships" not in owners.access.user(ACTOR)
    canonical = resident_record_domain.find_resident(owners.resident_id)
    assert binding in canonical["workspace_bindings"]
    execution = owners.scheduler.snapshot(request.execution_id)
    assert execution["status"] == "queued"
    assert execution["request"]["prompt"] == body.decode()
    assert execution["request"]["metadata"]["workspace_id"] == binding["workspace_id"]
    assert execution["request"]["actor"] == ACTOR
    assert execution["request"]["agent_id"] == owners.resident_id
    assert execution_count(owners) == 1
    return aggregate


def test_project_binding_resource_and_execution_follow_real_domain_ports(owners, record_property):
    """项目绑定资源与执行经真实领域端口持久化且可重开

    :module: lineage.service
    """
    binding, body, request, receipt = attach_and_submit(owners)
    aggregate = assert_separate_owners(owners, binding, body, request)
    assert receipt["execution_id"] == request.execution_id
    reset_lineage_data_store()
    assert lineage_aggregate.read_lineage_state(owners.lineage_id) == aggregate
    reopened_catalog = reopen_resident_catalog(owners)
    assert binding in reopened_catalog.get(owners.resident_id)["workspace_bindings"]
    fresh_queue = Scheduler()
    assert fresh_queue.snapshot(request.execution_id)["request"] == request.to_payload()
    fresh_access = PortalAccessStore()
    assert "memberships" not in fresh_access.user(ACTOR)
    fresh_descriptors = CollaborationDescriptorStore()
    fresh_index_store = resource_index_backend.IndexStore()
    fresh_index = resource_index_backend.ResourceIndexService(store=fresh_index_store, adapters=[], start_worker=False)
    fresh_resource = ResourceService(
        index_provider=fresh_index,
        collaboration_store=fresh_descriptors, registration_store=ResourceRegistrationStore(), resolver_loader=install_resolvers,
    )
    owners.monkeypatch.setattr(knowledge_backend, "get_resource_service", lambda: fresh_resource)
    owners.monkeypatch.setattr(knowledge_source, "get_resource_service", lambda: fresh_resource)
    owners.monkeypatch.setattr(knowledge_details, "get_resource_service", lambda: fresh_resource)
    owners.monkeypatch.setattr(resource_client, "get_resource_service", lambda: fresh_resource)
    assert fresh_resource.read_content(CONTENT_ID, actor=ACTOR)[0] == body
    assert binding in resident_record_domain.find_resident(owners.resident_id)["workspace_bindings"]
    fresh_index.adapter_layer.stop()
    record_property("point_id", POINT)
    record_property("owners", "Project registry -> project port -> Resident/Lineage -> Binding port -> Resource body -> Execution port -> durable queue; no worker or Provider")
    record_property("body_sha256", hashlib.sha256(body).hexdigest())


def test_another_reader_uses_the_same_committed_storage_path(owners, record_property):
    """非创建者读取资源并提交执行时仍经同一持久路径

    :module: resource.service
    """
    scoped_actor = "storage-scoped-reader"
    owners.access.upsert_user(
        scoped_actor,
        actor=ACTOR,
        status="active",

    )
    path = owners.content_path.parent
    domain_ports.resident_domain_port.add_resident_reference_workspace(owners.resident_id, workspace_path=str(path), actor=ACTOR)
    before_resident = deepcopy(resident_record_domain.find_resident(owners.resident_id))
    before_lineage = deepcopy(lineage_aggregate.read_lineage_state(owners.lineage_id))
    binding = next(item for item in before_resident["workspace_bindings"] if item["path"] == str(path))
    assert execution_count(owners) == 0
    owners.access.upsert_user(scoped_actor, actor=ACTOR)
    body, request, receipt = submit_bound_resource(
        owners, binding, resource_actor=scoped_actor
    )
    assert execution_count(owners) == 1
    reset_lineage_data_store()
    assert resident_record_domain.find_resident(owners.resident_id)["workspace_bindings"] == before_resident["workspace_bindings"]
    reopened_catalog = reopen_resident_catalog(owners)
    assert reopened_catalog.get(owners.resident_id)["workspace_bindings"] == before_resident["workspace_bindings"]
    after_lineage = lineage_aggregate.read_lineage_state(owners.lineage_id)
    assert after_lineage["nodes"][0]["status"] == "idle"
    assert not after_lineage["nodes"][0].get("last_execution")
    assert definition_projection(after_lineage) == definition_projection(before_lineage)
    assert CONTENT in owners.content_path.read_text()
    assert_separate_owners(owners, binding, body, request)
    record_property("point_id", POINT)
    record_property("authorization_boundary", "Another active user reads through the same Resource path while Binding, content and Execution remain independently committed")


def test_execution_identity_conflict_keeps_other_owners_and_first_receipt(owners, record_property):
    """执行标识冲突保留首次请求回执与其他领域数据

    :module: execution.persistence
    """
    binding, body, request, receipt = attach_and_submit(owners)
    aggregate = assert_separate_owners(owners, binding, body, request)
    conflicting = request.to_payload()
    conflicting["prompt"] = "UNCOMMITTED_EXECUTION_BODY_176"
    with pytest.raises(ValueError, match="different request"):
        domain_ports.execution_port.service().submit(ExecutionRequest.from_payload(conflicting))
    fresh_queue = Scheduler()
    assert fresh_queue.snapshot(request.execution_id)["request"] == request.to_payload()
    assert execution_count(owners) == 1
    repeated = domain_ports.execution_port.service().submit(request)
    assert repeated["execution_id"] == receipt["execution_id"]
    assert execution_count(owners) == 1
    assert owners.resource.read_content(CONTENT_ID, actor=ACTOR)[0] == body
    assert lineage_aggregate.read_lineage_state(owners.lineage_id) == aggregate
    assert_separate_owners(owners, binding, body, request)
    record_property("point_id", POINT)
    record_property("failure_boundary", "Execution owner rejects conflicting immutable request after prior owner commits; reopen retains first request and no foreign body in Lineage")
