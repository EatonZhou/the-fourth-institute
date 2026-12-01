"""Code-owned Tool identities through startup, installation and public APIs.

:module: platform.core
"""
import json
import os
from pathlib import Path
import subprocess
import sys

from unittest import mock

import pytest

from management_portal.resources import tool_store
from management_portal.resources.providers.tool import install_portal_tools, module_definitions
from tests.support.runtime_configuration_support import child_database_environment
from tests.support.permission_test_support import permissions, Fact
from tests.support.published_tool_test_support import engineering_tool_bundle, published_content_child_database


def test_startup_and_key_lookup_use_native_jsonb_storage():
    registry = tool_store.get_tool_store()
    registry.install()
    first = install_portal_tools(module_definitions())
    assert first and install_portal_tools(module_definitions()) == first
    for key, record in first.items():
        assert tool_store.get_tool_by_key(key) == record
    from psycopg.errors import UniqueViolation
    record = next(iter(first.values()))
    with pytest.raises(UniqueViolation):
        with registry.writer('tool') as writer:
            writer.put('tool', 'tool_ffffffffffff', {**record, 'resource_id': 'tool_ffffffffffff'})


def test_all_declarations_idempotent_refresh_and_retired_identity(monkeypatch):
    from management_portal.resources import tool_gateway as tools
    first = install_portal_tools(module_definitions())
    definitions = tools.builtin_tool_definitions()
    assert set(first) == {
        "builtin:hatg_instruction", "builtin:home_report", "builtin:notice_board",
        "builtin:paper", "builtin:pulse", "builtin:repo", "builtin:research_map",
        "builtin:telepus", "builtin:test_framework", "builtin:wall",
    }
    for key, record in first.items():
        assert record["mount"] == {"type": "builtin", "name": record["name"]}
        assert tool_store.get_tool_by_key(key) == record
        assert tool_store.builtin_tool_id(key) == record["resource_id"]
        # Repeated resolution on the installed database uses the same identity cache.
        with mock.patch.object(tool_store, "get_tool_by_key", side_effect=AssertionError("duplicate lookup")):
            assert tool_store.builtin_tool_id(key) == record["resource_id"]
    assert set(first["builtin:pulse"]["capabilities"]) == {"GetPulse", "PublishPulseItem", "UnpublishPulseItem"}
    audit = tool_store.get_tool_store().documents("tool_versions")
    assert install_portal_tools(module_definitions()) == first
    assert tool_store.get_tool_store().documents("tool_versions") == audit
    key = "builtin:pulse"
    monkeypatch.setattr(tools, "builtin_tool_definitions", lambda: {**definitions, key: dict(definitions[key], description="Updated")})
    refreshed = install_portal_tools(module_definitions())
    assert set(refreshed) == set(first)
    assert refreshed[key]["resource_id"] == first[key]["resource_id"]
    assert refreshed[key]["version"] == first[key]["version"] + 1
    assert refreshed[key]["description"] == "Updated"
    retired = install_portal_tools({k: value for k, value in module_definitions().items() if k != key})
    assert retired[key] == refreshed[key]
    assert tool_store.get_tool_by_key(key) == refreshed[key]


def test_separate_explicit_installers_converge():
    code = ('import json; from tests.support.runtime_configuration_support import bind_child_database; bind_child_database(); from management_portal.resources.providers.tool import install_portal_tools, module_definitions; '
            'print(json.dumps(install_portal_tools(module_definitions()), sort_keys=True))')
    processes = [subprocess.Popen([sys.executable, '-c', code], cwd=Path(__file__).resolve().parents[3],
                                  env=child_database_environment(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for _ in range(2)]
    try:
        results = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=45)
            assert process.returncode == 0, stderr
            results.append(json.loads(stdout))
        assert results[0] == results[1] == install_portal_tools(module_definitions())
        assert len(tool_store.list_tools()) == len(results[0])
        assert all(record['version'] == 1 for record in results[0].values())
        assert len(tool_store.get_tool_store().documents('tool_versions')) == len(results[0])
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate()


def test_builtin_readonly_at_real_public_entries(permissions, monkeypatch):
    from management_portal.hatg import routing
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    from management_portal.resources import isa
    from management_portal.resources.runtime import create_local_resource_service

    records = install_portal_tools(module_definitions())
    service = create_local_resource_service()
    # The real server warms its index and completes the permission instance
    # after code-owned identities are reconciled, before normal use.
    service.warm()
    service.complete_permission_instance()
    permissions.users('alice', category='intern')
    resident = 'resident_0123456789ab'
    permissions.place(Fact('lineage', 'lineage_0123456789ab', {}),
                      Fact('resident', resident, {'lineage': 'lineage_0123456789ab'}))
    monkeypatch.setattr(isa, '_service', lambda: service)
    for record in records.values():
        identifier = record['resource_id']
        for actor in ('alice', resident):
            assert permissions.holds(actor, '@admin', identifier)
            context = InstructionContext(actor, 'harness')
            read = routing.execute(InstructionCall('ReadResource', {'address': identifier}), context).raise_for_error()
            assert json.loads(read['text'])['tool_key'] == record['tool_key']
            for name, arguments in [('UpdateResource', {'resource_id': identifier, 'changes': {'title': 'edited'}}),
                                    ('UnregisterResource', {'resource_id': identifier})]:
                response = routing.execute(InstructionCall(name, arguments), context)
                assert response.error['code'] == 'instruction.forbidden'
                assert '内置' in response.error['message']
        assert tool_store.get_tool(identifier) == record


@pytest.mark.parametrize("installed_first", [False, True])
def test_normal_resource_main_preserves_installed_content(tmp_path, monkeypatch, installed_first):
    from management_portal.resources import server
    from management_portal.resources.runtime import create_local_resource_service

    monkeypatch.setattr(sys, 'argv', ['resource-service', '--socket', str(tmp_path / 'resource.sock')])
    monkeypatch.setattr(server, 'get_resource_service', create_local_resource_service)
    before = install_portal_tools(module_definitions()) if installed_first else {}
    from management_portal.resources.providers import tool
    monkeypatch.setattr(tool, 'module_definitions', lambda: (_ for _ in ()).throw(AssertionError('unpublished declarations read')))
    observed = []

    def serve_and_stop(service_server):
        try:
            assert isinstance(service_server, server.ResourceServiceServer)
            records = tool_store.list_tools()
            assert any(record['tool_key'] == 'builtin:hatg_instruction' for record in records) == installed_first
            observed.append(records)
        finally:
            service_server.server_close()

    monkeypatch.setattr(server, 'serve_until_stopped', serve_and_stop)
    assert server.main() == 0
    assert server.main() == 0
    assert observed[0] == observed[1]
    assert {row["tool_key"]: row for row in observed[0]} == before


def test_installer_registers_without_starting_services(engineering_tool_bundle, published_content_child_database, monkeypatch):
    from management_common.runtime_configuration import configuration
    monkeypatch.setenv("PORTAL_DATABASE_URL", configuration().database_url)
    from scripts.tfi_release_initialization import initialize

    manifest = engineering_tool_bundle
    first = initialize(str(manifest))
    assert first['work_dispatched'] is False
    assert first['portal_tools']['builtin:hatg_instruction'].startswith('tool_')
    before = tool_store.list_tools()
    second = initialize(str(manifest))
    assert second['portal_tools'] == first['portal_tools']
    assert tool_store.list_tools() == before


def test_invalid_code_declaration_cannot_partially_register(monkeypatch):
    from management_portal.resources import tool_gateway as tools
    definitions = tools.builtin_tool_definitions()
    definitions["builtin:pulse"]["mount"]["name"] = "paper"
    monkeypatch.setattr(tools, "builtin_tool_definitions", lambda: definitions)
    with pytest.raises(ValueError):
        install_portal_tools(module_definitions())
    assert tool_store.list_tools() == []
