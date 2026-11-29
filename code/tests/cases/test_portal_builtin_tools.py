"""Code-owned Tool identities through startup, installation and public APIs.

:module: platform.core
"""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from management_portal.application_tool_contracts import ApplicationToolDeclaration, tool_declarations
from management_portal.resources import tool_store
from management_portal.resources.providers.tool import ensure_portal_tools
from tests.cases.permission_test_support import permissions, Fact


def test_startup_and_key_lookup_support_existing_text_storage():
    registry = tool_store.get_registry_store()
    registry._ensure()
    from tests.cases.registry_history_support import retained_registry_column
    with retained_registry_column(registry, 'text'):
        try:
            first = ensure_portal_tools()
            assert first and ensure_portal_tools() == first
            for key, record in first.items():
                assert tool_store.get_tool_by_key(key) == record
            # This is still a unique key constraint, including on historical TEXT rows.
            from psycopg.errors import UniqueViolation
            record = next(iter(first.values()))
            with pytest.raises(UniqueViolation):
                with registry.writer('tool') as writer:
                    writer.put('tool', 'tool_ffffffffffff', {**record, 'resource_id': 'tool_ffffffffffff'})
        finally:
            with registry.database.transaction() as connection:
                connection.execute('DROP INDEX IF EXISTS tool_key_unique')


def test_all_declarations_idempotent_refresh_and_retired_identity(monkeypatch):
    from management_portal import application_tool_contracts

    first = ensure_portal_tools()
    declarations = tool_declarations()
    assert set(first) == {'portal:hatg_instruction', *('portal:' + ref.split(':', 1)[1] for ref in declarations)}
    for ref, declaration in declarations.items():
        record = first['portal:' + ref.split(':', 1)[1]]
        assert record['mount'] == {'type': 'portal', 'name': declaration.name}
        assert record['title'] == declaration.name
        assert record['description'] == declaration.description
        assert declaration.name in record['usage']
        assert len(record['description']) + len(record['usage']) <= 16000
        assert 'created_by' not in record and 'owner' not in record
        assert tool_store.get_tool_by_key(record['tool_key']) == record
    registry = tool_store.get_registry_store()
    audit = registry.documents('tool_versions')
    assert ensure_portal_tools() == first
    assert registry.documents('tool_versions') == audit

    original = next(iter(declarations.values()))
    key = 'portal:' + original.ref.split(':', 1)[1]
    changed = ApplicationToolDeclaration(ref=original.ref, name='ChangedModelFunction', description='Changed by code')
    monkeypatch.setattr(application_tool_contracts, 'tool_declarations', lambda: {changed.ref: changed})
    refreshed = ensure_portal_tools()
    assert set(refreshed) == set(first)  # Absent declarations remain readable.
    assert refreshed[key]['resource_id'] == first[key]['resource_id']
    assert refreshed[key]['version'] == first[key]['version'] + 1
    assert refreshed[key]['mount']['name'] == 'ChangedModelFunction'
    assert refreshed[key]['created_at'] == first[key]['created_at']
    assert {k: v for k, v in refreshed.items() if k != key} == {k: v for k, v in first.items() if k != key}
    assert ensure_portal_tools() == refreshed


def test_separate_process_startups_converge():
    code = ('import json; from management_portal.resources.providers.tool import ensure_portal_tools; '
            'print(json.dumps(ensure_portal_tools(), sort_keys=True))')
    processes = [subprocess.Popen([sys.executable, '-c', code], cwd=Path(__file__).resolve().parents[2],
                                  env=dict(os.environ), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for _ in range(2)]
    try:
        results = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=45)
            assert process.returncode == 0, stderr
            results.append(json.loads(stdout))
        assert results[0] == results[1] == ensure_portal_tools()
        assert len(tool_store.list_tools()) == len(results[0])
        assert all(record['version'] == 1 for record in results[0].values())
        assert len(tool_store.get_registry_store().documents('tool_versions')) == len(results[0])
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

    records = ensure_portal_tools()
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


def test_normal_resource_main_registers_before_listening(tmp_path, monkeypatch):
    from management_portal.resources import server
    from management_portal.resources.runtime import create_local_resource_service

    monkeypatch.setattr(sys, 'argv', ['resource-service', '--socket', str(tmp_path / 'resource.sock')])
    monkeypatch.setattr(server, 'get_resource_service', create_local_resource_service)
    observed = []

    def serve_and_stop(service_server):
        try:
            assert isinstance(service_server, server.ResourceServiceServer)
            records = tool_store.list_tools()
            assert any(record['tool_key'] == 'portal:hatg_instruction' for record in records)
            observed.append(records)
        finally:
            service_server.server_close()

    monkeypatch.setattr(server, 'serve_until_stopped', serve_and_stop)
    assert server.main() == 0
    assert server.main() == 0
    assert observed[0] == observed[1]


def test_installer_registers_without_starting_services(tmp_path):
    from scripts.tfi_release_initialization import initialize

    manifest = tmp_path / 'engineering.json'
    manifest.write_text('{}')
    first = initialize(str(manifest))
    assert first['work_dispatched'] is False
    assert first['portal_tools']['portal:hatg_instruction'].startswith('tool_')
    before = tool_store.list_tools()
    second = initialize(str(manifest))
    assert second['portal_tools'] == first['portal_tools']
    assert tool_store.list_tools() == before


def test_invalid_code_declaration_cannot_partially_register(monkeypatch):
    from management_portal import application_tool_contracts
    declaration = ApplicationToolDeclaration(ref='application:oversized', name='Oversized', description='x' * 16001)
    monkeypatch.setattr(application_tool_contracts, 'tool_declarations', lambda: {declaration.ref: declaration})
    with pytest.raises(ValueError):
        ensure_portal_tools()
    assert tool_store.list_tools() == []
