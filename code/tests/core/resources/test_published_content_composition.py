"""Explicit publication owner ordering and export boundaries (isolated PostgreSQL).

:module: platform.core
"""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import portal_content_install as content
from tests.support.published_tool_test_support import engineering_tool_bundle, published_content_child_database


def test_all_owners_partial_failure_and_same_source_retry(engineering_tool_bundle, published_content_child_database, monkeypatch):
    from management_portal.resources import tool_store
    from management_portal.society_service.templates import persistence, store
    original = content._worker
    order = []
    def fail(code, instance, python, *, owner='tools'):
        order.append(owner)
        if owner == 'templates':
            raise RuntimeError('template worker failure')
        return original(code, instance, python, owner=owner)
    with monkeypatch.context() as patch:
        patch.setattr(content, '_worker', fail)
        with pytest.raises(content.ContentInstallationError) as caught:
            content.install_engineering_content(engineering_tool_bundle, os.environ['PORTAL_INSTANCE_ROOT'])
    report = caught.value.content_report
    assert order == ['permission', 'tools', 'templates']
    assert report['status'] == 'failed' and report['failed_owner'] == 'templates'
    assert set(report['owners']) == {'permission', 'tools'}
    before_tools = tool_store.get_registry_store().documents('tool_versions')
    result = content.install_engineering_content(engineering_tool_bundle, os.environ['PORTAL_INSTANCE_ROOT'])
    assert result['status'] == 'installed'
    assert set(result['owners']) == {'permission', 'tools', 'templates'}
    assert result['source'] == report['source']
    assert tool_store.get_registry_store().documents('tool_versions') == before_tools
    template_id = next(iter(result['owners']['templates']['templates'].values()))
    published = store.get(template_id)
    # Runtime source is no longer the restore authority.
    from management_portal.society_service.templates import builtins
    monkeypatch.setattr(builtins, 'definitions', lambda: (_ for _ in ()).throw(AssertionError('dirty source')))
    edited = store.save({}, 'alice', template_id=template_id, transform=lambda previous: {**previous, 'title': 'My edit'})
    assert edited['title'] == 'My edit'
    assert content.install_engineering_content(engineering_tool_bundle, os.environ['PORTAL_INSTANCE_ROOT']) == result
    assert store.get(template_id) == edited
    assert store.restore(template_id, 'alice')['title'] == published['title']


def test_permission_json_activation_selects_actual_loaded_readers():
    from scripts.tfi_development_runtime import affected
    readers = {'resource': {'management_portal.permission_system.scheme.repository'},
               'society': {'management_portal.society_service.templates.store'},
               'execution': set(), 'web': {'management_portal.permission_system.scheme.repository'},
               'dev-web': set(), 'gateway': set()}
    paths = ['code/management_portal/permission_system/scheme/builtin/default.json']
    assert affected(paths, readers, managed=('resource', 'society', 'execution')) == ['resource', 'web']
    assert affected(['code/unrelated/data.json'], readers, managed=('resource', 'society', 'execution')) == []


def test_export_retains_retired_template_restore_source():
    from copy import deepcopy
    from types import SimpleNamespace
    from tests.support.distribution_lineage_options_test_support import ExportSource
    from tests.support.distribution_resource_dependencies_test_support import selected
    from management_portal.distribution.selection import resolve
    from management_portal.society_service.templates import store
    declaration = {'builtin_key': 'retired_recipe', 'template_id': 'template_ffffffffffff',
                   'kind': 'prompt', 'title': 'Retired', 'body': {'message': 'Frozen published'}}
    store.install_builtins([declaration])
    store.delete(declaration['template_id'])
    store.install_builtins([])
    with store.database().read() as connection:
        rows = store.read_rows(connection, 'builtin_template_sources')
        ledger = store.read_rows(connection, 'installed_builtins')
    source = ExportSource()
    source.tables['templates', 'templates'] = SimpleNamespace(columns={})
    source.data['templates', 'templates'] = []
    for name, data in [('builtin_template_sources', rows), ('installed_builtins', ledger)]:
        source.tables['templates', name] = SimpleNamespace(columns={})
        source.data['templates', name] = deepcopy(data)
    result = resolve(selected(), source)
    assert result['tables']['templates', 'builtin_template_sources'] == rows
    assert result['tables']['templates', 'installed_builtins'] == ledger
    assert result['tables']['templates', 'templates'] == []


def test_permission_export_uses_its_source_snapshot_not_local_database(monkeypatch):
    from copy import deepcopy
    from management_portal.permission_system.engine.store import Store
    from management_portal.distribution.permissions import selected_permissions
    from management_portal.permission_system.scheme import repository
    from management_portal.permission_system.scheme.compiler import compile_scheme
    store = Store()
    with store.read() as connection:
        row = store.execute(connection, 'SELECT * FROM {s}.published_builtins').fetchone()
    calls = []
    class Source:
        tables = {('permission', 'schemes')}
        def rows(self, schema, table, **kwargs):
            calls.append((schema, table))
            return [deepcopy(dict(row))] if table == 'published_builtins' else []
    monkeypatch.setattr(repository, 'builtin_documents', lambda: (_ for _ in ()).throw(AssertionError('dirty source')))
    monkeypatch.setattr(repository.Schemes, '_published', lambda *_: (_ for _ in ()).throw(AssertionError('wrong DB')))
    result = selected_permissions(Source(), [{'id': 'default', 'instance': True}], set())
    assert result['schemes'] == []
    assert ('permission', 'published_builtins') in calls


def test_new_empty_owner_schemas_accept_verified_content(engineering_tool_bundle, published_content_child_database, tmp_path, monkeypatch):
    from tests.support.runtime_configuration_support import configured_runtime
    from management_common.runtime_configuration import configuration
    from management_common.instance.manifest import load
    from management_portal.distribution.seed_initialization import initialize
    from management_portal.permission_system.scheme.repository import Schemes
    from management_portal.permission_system.engine.store import Store
    from management_portal.society_service.templates import store
    from tests.support.instance_test_support import write_instance
    from management_portal import permission_system
    root = write_instance(tmp_path / 'new-instance')
    instance = load(root)
    monkeypatch.setenv('PORTAL_INSTANCE_ROOT', str(root))
    monkeypatch.setattr(permission_system, 'configured_mode', lambda: permission_system.PAR)
    permission_system.forget_implementation()
    project = instance.area('projects') / 'SeedProject'
    project.mkdir(parents=True)
    (project / 'summary.md').write_text('Synthetic seed project')
    with configured_runtime(instance=instance, database_namespace=configuration().database_namespace + '_e5'):
        manifest = {'run_id': instance.document['seed_version'],
                    'minimal_seed': {'schema': 'tfi.minimal-seed.v1', 'source_sha256': '0'*64,
                                     'projects': [{'id': 'SeedProject', 'description': 'Seed', 'optional': False}]}}
        assert initialize(manifest, instance)['work_dispatched'] is False
        with pytest.raises(RuntimeError, match='Install published permission'):
            Schemes(Store()).get('default')
        result = content.install_engineering_content(engineering_tool_bundle, instance.root)
        assert result['status'] == 'installed'
        assert Schemes(Store()).get('default')['builtin'] is True
        assert store.all_templates()


def test_copied_permission_source_compiles_without_installed_database(engineering_tool_bundle):
    from management_portal.distribution.permissions import adapt_builtin_schemes
    result = adapt_builtin_schemes(engineering_tool_bundle.parent / 'code')
    assert result['status'] == 'passed'
    assert result['schemes'] and all(row['compiled_digest'] for row in result['schemes'])
