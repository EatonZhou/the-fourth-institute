"""Shared fixtures and builders for cross owner storage integration."""

import builtins
import io
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
import pytest
import knowledge_board_lan.knowledge_backend as knowledge_backend
import knowledge_board_lan.knowledge_details as knowledge_details
import knowledge_board_lan.knowledge_source as knowledge_source
from management_portal.permission_system.access import portal_access_control; from management_portal.workbench.integration import resource_index_backend
from management_portal.resources import resource_index_knowledge, resource_index_records; from management_portal.workbench.integration import resource_index_registries
from management_portal.execution.agent_data import data_store as agent_data_store; from management_portal.execution import service as execution_service
from management_portal.execution.accounts.accounts import ExecutionAccounts
from management_portal.execution.scheduler.service import Scheduler
from management_portal.society_service import domain_ports, execution_client, project_domain, resource_client; from management_portal.society_service.resident import hatg_credentials as resident_hatg_credentials
from management_portal.society_service.lineage import aggregate as lineage_aggregate
from management_portal.permission_system.access.portal_access_control import PortalAccessStore
from management_portal.resources import ResourceService
from management_portal.resources.collaboration_registry import CollaborationDescriptorStore
from management_portal.resources.providers import collaboration, knowledge, project
from management_portal.resources.registration import ResourceRegistrationStore
import management_portal.resources as resources
from tests.support.registry_support import ProjectRegistryYaml, write_projects
from management_portal.execution.providers.codex import runtime_settings as codex_runtime_settings
from tests.support.instance_test_support import lineage_folders
from tests.support.directory_fixture_support import install_directory_owners


ACTOR = "storage-fixture"


PROJECT = "StorageOwnerFixture"


CONTENT_ID = "concept_030303030176"


CONTENT = "RESOURCE_BODY_ONLY_176: an independently owned contract."


_RESOURCE_CLIENT_METHODS = {
    name: getattr(resource_client, name)
    for name in (
        "sync_lineage",
        "sync_resident_resource_bundles",
        "workspace_id_for_path",
        "project_ids_for_path",
        "project_root",
        "project_roots",
    )
}


class InProcessExecutionClient:
    def __init__(self, server):
        self.server = server

    def request(self, method, params, **kwargs):
        return self.server.dispatch(method, params)


def install_resolvers(service):
    knowledge.install_resolver(service)
    collaboration.install_resolver(service)


@pytest.fixture
def owners(tmp_path, monkeypatch, registered_portal_tools, request):
    def forbidden(*args, **kwargs):
        raise AssertionError("Network, Provider and subprocess access is forbidden")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    original_open = builtins.open
    original_io_open = io.open
    guard_active = True

    def deactivate_guard():
        nonlocal guard_active
        guard_active = False

    # Libraries may retain open by value; this guard belongs to this fixture only.
    request.addfinalizer(deactivate_guard)

    def check_file(path, mode="r"):
        if not guard_active or isinstance(path, int):
            return
        target = Path(path).expanduser().resolve(strict=False)
        if target.is_relative_to(Path(__file__).resolve().parents[2]) and not any(flag in mode for flag in "wax+"):
            return
        shared_data = any(str(target).startswith(prefix) for prefix in (
            "/share/Projects/", "/share/Agents/", str(Path.home() / ".tfi/secrets") + "/",
        ))
        if not target.is_relative_to(tmp_path) and (shared_data or any(flag in mode for flag in "wax+")):
            raise AssertionError(f"Fixture filesystem access escaped: {target}")

    def safe_open(path, mode="r", *args, **kwargs):
        check_file(path, mode)
        return original_open(path, mode, *args, **kwargs)

    def safe_io_open(path, mode="r", *args, **kwargs):
        check_file(path, mode)
        return original_io_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", safe_open)
    monkeypatch.setattr(io, "open", safe_io_open)
    for method_name, implementation in _RESOURCE_CLIENT_METHODS.items():
        monkeypatch.setattr(resource_client, method_name, implementation)
    project_root = tmp_path / "Projects"
    monkeypatch.setattr(project, "PROJECTS_ROOT", project_root)
    monkeypatch.setattr(project_domain, "PROJECTS_ROOT", project_root)
    monkeypatch.setattr(lineage_aggregate, "DATA_ROOT", tmp_path / "lineage")
    lineage_folders(monkeypatch, tmp_path / "lineages", projects=project_root)
    # Install triggers before a Project write can wake the index worker.
    install_directory_owners()
    registry = ProjectRegistryYaml()
    write_projects({
        "schema_version": 1,
        "projects": [],
        "status_vocab": ["active"],
    })
    monkeypatch.setattr(resident_hatg_credentials, "TOKEN_ROOT", tmp_path / "credentials")
    monkeypatch.setattr(
        codex_runtime_settings,
        "codex_runtime_catalog",
        lambda *, account_id="": {
            "account_id": account_id,
            "models": ["gpt-6-astra"],
            "default_model": "gpt-6-astra",
            "default_reasoning_effort": "xhigh",
            "default_efforts_by_model": {"gpt-6-astra": "xhigh"},
            "efforts_by_model": {"gpt-6-astra": ["xhigh"]},
            "service_tiers_by_model": {"gpt-6-astra": []},
        },
    )
    access = PortalAccessStore()
    access.upsert_user(ACTOR, actor=ACTOR, status="active")
    access.upsert_user("storage-outsider", actor=ACTOR, status="active")
    access_factory = portal_access_control.get_portal_access_store
    for module in tuple(sys.modules.values()):
        if module is not None and getattr(module, "get_portal_access_store", None) is access_factory:
            monkeypatch.setattr(module, "get_portal_access_store", lambda: access)
    monkeypatch.setattr(portal_access_control, "get_portal_access_store", lambda: access)
    monkeypatch.setattr(project, "get_portal_access_store", lambda: access)
    descriptors = CollaborationDescriptorStore()
    registrations = ResourceRegistrationStore()
    index_store = resource_index_backend.IndexStore()
    project_adapter = resource_index_registries.ProjectRegistryAdapter()
    index = resource_index_backend.ResourceIndexService(
        store=index_store,
        adapters=[project_adapter, resource_index_knowledge.ProjectKnowledgeAdapter(),
                  resource_index_registries.CollaborationRegistryAdapter()],
        start_worker=False,
    )
    resource = ResourceService(
        index_provider=index,
        collaboration_store=descriptors, registration_store=registrations,
        resolver_loader=install_resolvers,
    )
    monkeypatch.setattr(resource_client, "get_resource_service", lambda: resource)
    monkeypatch.setattr(resources, "get_resource_service", lambda: resource)
    monkeypatch.setattr(knowledge_backend, "get_resource_service", lambda: resource)
    monkeypatch.setattr(knowledge_source, "get_resource_service", lambda: resource)
    monkeypatch.setattr(knowledge_details, "get_resource_service", lambda: resource)
    monkeypatch.setattr(resource_index_backend, "get_service", lambda: index)
    for method_name in (
        "sync_lineage",
        "sync_resident_resource_bundles",
    ):
        monkeypatch.delitem(
            domain_ports.resource_port.__dict__, method_name, raising=False,
        )
    monkeypatch.setattr(domain_ports.resource_port, "_implementation", resource_client)
    data = agent_data_store.AgentDataStore()
    scheduler = Scheduler(quota_reserve_enabled=False)
    publisher = SimpleNamespace(publish=lambda *args, **kwargs: None)
    monkeypatch.setattr(execution_service, "get_notification_publisher", lambda: publisher)
    preparation = execution_service.ExecutionPreparation(accounts=ExecutionAccounts(()))
    server = execution_service.ExecutionServiceServer(
        tmp_path / "fixture-execution.sock", scheduler, preparation=preparation, agent_data=data,
    )
    execution = execution_service.ExecutionService(client=InProcessExecutionClient(server))
    monkeypatch.setattr(execution_client, "service", lambda: execution)
    monkeypatch.delitem(
        domain_ports.execution_port.__dict__, "service", raising=False,
    )
    monkeypatch.setattr(domain_ports.execution_port, "_implementation", execution_client)
    monkeypatch.setattr(agent_data_store, "get_agent_data_store", lambda: data)
    # The isolated account fixtures predate AI backend identities. Mirror startup registration.
    from management_portal.execution.accounts import backends
    backends.reconcile()
    assert domain_ports.resource_port._implementation is resource_client
    assert domain_ports.execution_port._implementation is execution_client
    assert domain_ports.execution_port.service() is execution
    project_record = project.register_project(
        {"id": PROJECT, "description": "PROJECT_REGISTRY_ONLY_176", "project_type": "other", "initial_admin_ids": [ACTOR]},
        actor=ACTOR, access_store=access,
    )
    records, source_state = project_adapter.scan()
    index_store.publish_snapshot("project", records, source_state)
    domain_ports.project_domain_port.validate_existing_project_selection({"project_id": PROJECT})
    record = domain_ports.resident_domain_port.register_resident({
        "kind": "project", "project_id": PROJECT, "title": "Owner storage fixture",
        "backend": "codex",
        "mode": "new_session",
    }, ACTOR)
    resident_id = record["resident_id"]
    lineage_id = record["lineage_id"]
    created = knowledge_backend.register_item("concept", CONTENT_ID, {
        "project_id": PROJECT, "title": "Isolated body", "body": CONTENT,
    }, actor=ACTOR)
    content_path = Path(created["path"])
    assert content_path.is_relative_to(tmp_path)
    knowledge_record = resource_index_records.resource_record(
        resource_id=CONTENT_ID, resource_type="concept", title="Isolated body",
        adapter="project_knowledge", path=content_path, facets=["knowledge"],
        attributes={
            "project_ids": [PROJECT], "project_status": "active",
            "type": "concept", "filename": content_path.name,
            "content_root": str(content_path.parent), "file_count": 1,
        },
    )
    index_store.publish_snapshot("project_knowledge", [knowledge_record], {})
    assert index_store.get(CONTENT_ID, actor=ACTOR)["resource_id"] == CONTENT_ID
    context = SimpleNamespace(
        root=tmp_path, project_root=project_root / PROJECT, registry=registry,
        resource=resource, access=access, descriptors=descriptors,
        index=index, index_store=index_store, registrations=registrations,
        content_path=content_path, resident_id=resident_id, lineage_id=lineage_id,
        record=record, scheduler=scheduler, server=server, execution=execution,
        data=data, project_record=project_record, monkeypatch=monkeypatch,
    )
    try:
        yield context
    finally:
        try:
            server.server_close()
            with scheduler.changes._listener_guard:
                listener = scheduler.changes._listener_thread
            if listener is not None:
                listener.join(timeout=5.0)
                if listener.is_alive():
                    raise RuntimeError("Test scheduler listener did not stop")
        finally:
            index.adapter_layer.stop()
