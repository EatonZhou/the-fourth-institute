"""Architecture observations and the product Python dependency invariant.

:module: spec.design-governance
:design: decision_15aab18c0ab3
:risk: no-external-side-effects
"""
import json
from textwrap import dedent

from scripts import check_portal_architecture as check


def report(root, files, instructions=None):
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(body))
    result = check.observe_dependencies(check.Repository(root), instructions)
    assert result['source']['errors'] == []
    return result


def test_runtime_cycles_ignore_type_only_imports_and_package_forwarders(tmp_path):
    files = {
        'management_portal/web/a.py': '''
            from . import b
            from typing import TYPE_CHECKING as checking
            if checking and extra_types:
                from . import c
            else:
                from . import d
        ''',
        'management_portal/web/b.py': '''
            from .a import A
            async def later():
                from . import c
        ''',
        'management_portal/web/c.py': 'from . import a',
        'management_portal/web/d.py': 'import typing as t\nif t.TYPE_CHECKING:\n from . import a',
        'management_portal/web/__init__.py': 'from . import a, b, c',
    }
    result = report(tmp_path, files)
    groups = result['cycles']
    assert groups['top_level']['groups'] == [['management_portal.web.a', 'management_portal.web.b']]
    assert groups['including_local']['groups'] == [['management_portal.web.' + x for x in 'abc']]
    assert groups['top_level']['edges'] == 4
    assert groups['including_local']['edges'] == 5


def test_cycle_examples_include_the_exact_deferred_edge(tmp_path):
    result = report(tmp_path, {
        'management_portal/web/a.py': 'from . import b',
        'management_portal/web/b.py': 'def run():\n    from . import c',
        'management_portal/web/c.py': 'from . import a',
    })
    assert result['cycles']['top_level']['sizes'] == []
    example = result['cycles']['including_local']['sizes'][0]['example']
    assert [(x['path'].split('/')[-1], x['line'], x['target'].split('.')[-1], x['deferred'])
            for x in example] == [('a.py', 1, 'b', False), ('b.py', 2, 'c', True), ('c.py', 1, 'a', False)]


def test_recognizes_dynamic_providers_deferred_names_worker_paths_scripts_and_configuration(tmp_path):
    files = {
        'management_portal/resources/providers/__init__.py': 'Plugin(f"{__name__}.indexed")',
        'management_portal/society_service/wiring.py': '''
            deferred('.resident.tool_defaults', 'migrate')
            worker = root / 'resources' / 'resource_source_changes.py'
            subprocess.Popen([sys.executable, worker])
        ''',
        'scripts/recover.py': 'from management_portal.features.article import restore_commit',
        'management_portal/resources/providers/indexed.py': '',
        'management_portal/resources/resource_source_changes.py': '',
        'management_portal/society_service/resident/tool_defaults.py': '',
        'management_portal/features/article/restore_commit.py': '',
        'management_portal/resources/cli.py': '',
        'pyproject.toml': '[project.scripts]\nrestore = "management_portal.resources.cli:main"',
        'management_portal/features/paper/resource_types/paper.json': '{"provider":"management_portal.features.paper.resolver:install"}',
        'management_portal/features/paper/resolver.py': '',
        'management_portal/resources/sample_maintenance.py': '',
        'tests/test_maintenance.py': 'from management_portal.resources import sample_maintenance',
    }
    observed = report(tmp_path, files)['unreferenced_candidates']
    assert observed == ['management_portal.resources.sample_maintenance', 'management_portal.society_service.wiring']


def test_storage_reports_aliases_injected_handles_and_same_owner_exclusion(tmp_path):
    result = report(tmp_path, {
        'management_portal/execution/agent_data/data_store.py': 'class AgentDataStore: pass',
        'management_portal/society_service/resident/repository.py': '''
            from management_portal.execution.agent_data.data_store import AgentDataStore as Store
            class Repository:
                def __init__(self, store: Store):
                    self.agent_data = store
                def apply(self):
                    self.agent_data.read_chat()
                    self.agent_data.update_chat_message()
                    unrelated.update_favorite()
        ''',
        'management_portal/society_service/resident/reconcile.py': '''
            def record(repository):
                repository.agent_data.put_operation_record()
        ''',
        'management_portal/execution/agent_data/local.py': '''
            from .data_store import AgentDataStore
            AgentDataStore().update_chat_message()
        ''',
        'management_portal/resources/registry_store.py': 'def get_registry_store(): pass',
        'management_portal/web/admin.py': '''
            def cross_domain():
                from management_portal.resources import registry_store as storage
                db = storage.get_registry_store()
                db.writer()
            def independent(db):
                db.delete()
        ''',
    })
    agent, registry = result['cross_owner_storage']
    assert (agent['caller'], agent['owner']) == ('society_service', 'execution.agent_data')
    assert agent['write_methods'] == ['put_operation_record', 'update_chat_message']
    assert {(s['kind'], s['name']) for s in agent['sites']} == {
        ('import', ''), ('read', 'read_chat'), ('write', 'update_chat_message'), ('inferred_write', 'put_operation_record')}
    assert registry['write_methods'] == ['writer']


def test_transaction_interface_does_not_exempt_other_storage_calls(tmp_path):
    result = report(tmp_path, {
        'management_portal/execution/transaction_facts.py': 'def input_facts(): pass',
        'management_portal/society_service/lineage/history.py': """
            from management_portal.execution import transaction_facts as facts
            facts.input_facts()
            facts.write()
        """,
    })
    sites = result['cross_owner_storage'][0]['sites']
    assert {site['name']: site['access'] for site in sites} == {
        '': 'owner_interface_import', 'input_facts': 'owner_transaction_interface', 'write': 'review',
    }


def test_http_duplicates_require_a_route_a_capability_and_no_page_reference(tmp_path):
    files = {
        'management_portal/web/http_admin.py': '''
            RouteDefinition('POST', '/api/admin/network', set_network)
            RouteDefinition('POST', '/api/admin/instances', set_instance)
            RouteDefinition('GET', '/api/admin/instances', get_instances)
            RouteDefinition('POST', '/api/agent-status/refresh', refresh)
            RouteDefinition('GET', '/knowledge/api/item-chat/attachment-image', image)
        ''',
        'management_portal/static/operations.mjs': "fetch('/api/admin/network', {method:'POST'})",
        'management_portal/templates/status.html': "<script>fetch(`/api/agent-status/${action}`)</script>",
        'scripts/old.py': 'request("/api/admin/instances")',
        'tests/client.js': "fetch('/api/admin/instances')",
        'management_portal/features/wall/http.py': "RouteDefinition('POST', '/api/wall/', handler, match='prefix')",
        'management_portal/features/wall/backend.py': "def handle_post(path):\n handlers = {'review': review, 'edit': edit}",
        'management_portal/features/wall/tools.py': "capability('SetWallBlockReviewed', params)",
        'management_portal/features/wall/feature.py': "FEATURE = {'contributions': {'tools.declarations': 'management_portal.features.wall.tools'}}",
    }
    result = report(tmp_path, files, ['SubmitPortalInstanceAction', 'UpdatePortalNetworkProxy', 'RefreshAgentStatusSummary'])
    assert [(r['method'], r['path'], r['operation']) for r in result['duplicate_http_routes']] == [
        ('POST', '/api/admin/instances', 'SubmitPortalInstanceAction'),
        ('POST', '/api/wall/review', 'SetWallBlockReviewed'),
    ]


def test_snapshot_cli_reports_partial_observations_without_release_deviations(tmp_path, capsys):
    path = tmp_path / 'management_portal/web/invalid.py'
    path.parent.mkdir(parents=True)
    path.write_text('def bad(\n')
    assert check.main(['--repo-root', str(tmp_path), '--output-dir', str(tmp_path / 'out'), '--dependencies-only']) == 0
    output = json.loads(capsys.readouterr().out)
    report_data = json.loads((tmp_path / 'out' / output['report']).read_text())
    assert report_data['source']['errors'] == [{'path': 'management_portal/web/invalid.py', 'error': 'SyntaxError'}]


def test_dependency_cli_does_not_report_a_clean_scan_for_the_wrong_root(tmp_path, capsys):
    package = tmp_path / 'code/management_portal'
    package.mkdir(parents=True)
    (package / 'app.py').write_text('from typing import Any\n')
    output = tmp_path / 'out'
    arguments = ['--dependencies-only', '--output-dir', str(output), '--repo-root']
    assert check.main([*arguments, str(tmp_path)]) == 2
    empty = json.loads(capsys.readouterr().out)
    assert empty['source']['errors'][0]['error'] == 'no_product_sources'
    assert empty['counts'] == {}
    assert check.main([*arguments, str(package.parent)]) == 0
    measured = json.loads(capsys.readouterr().out)
    assert measured['source']['modules'] == 1
    assert measured['source']['errors'] == []
    assert measured['counts']['top_level_sccs'] == 0


def test_product_python_imports_remain_acyclic():
    """Include function-local imports so deferring an import cannot hide a cycle."""
    report = check.observe_dependencies(check.Repository(check.ROOT))
    assert not report["source"]["errors"], report["source"]["errors"][:5]
    assert report["source"]["modules"] > 0
    cycles = report["cycles"]["including_local"]["groups"]
    assert not cycles, cycles[:5]


def test_transaction_calls_include_aliases_but_not_deferred_callbacks(tmp_path):
    result = report(tmp_path, {'management_portal/web/example.py': """
        from management_portal.hatg.isa_client import call as invoke
        from management_portal.resources.runtime import get_resource_service as client
        from management_common import service_rpc as rpc
        with store.transaction(), lock():
            later = lambda: invoke()
            def notify():
                rpc.exchange()
            with store.read_current():
                client().get()
            invoke()
            rpc.exchange()
        invoke()
    """})
    assert [(row['context'], row['callee'].split('.')[-1]) for row in result['transaction_calls']] == [
        ('read_current', 'get'), ('transaction', 'call'), ('transaction', 'exchange'),
    ]
    assert result['counts']['transaction_call_candidates'] == 3


def test_guarded_io_recognizes_resident_and_conversation_scopes(tmp_path):
    result = report(tmp_path, {'management_portal/society_service/sample.py': """
        from .domain_ports import execution_port as execution
        from . import resource_client
        with owner.state_lock(rid):
            execution.promote_initialization_session()
            def delayed():
                resource_client.get(rid)
            with event.protocol_scope(rid):
                resource_client.resolve(ref)
                file.read_bytes()
            open(path)
        file.write_text('done')
    """})
    assert [(r['context'], r['callee'].split('.')[-1]) for r in result['transaction_calls']] == [
        ('state_lock', 'promote_initialization_session'), ('protocol_scope', 'resolve')]
    assert [r['context'] for r in result['file_calls']] == ['protocol_scope', 'state_lock']
