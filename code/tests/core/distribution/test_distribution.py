"""Release invariants verified against isolated PostgreSQL and real files.

:module: platform.core

:feature: workbench
"""
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path
import json
import subprocess
from types import SimpleNamespace

import pytest

from management_portal.distribution.store import ReleaseStore, database, digest
from management_portal.distribution.engineering import generate, inventory, tree_digest
from management_portal.distribution.sanitize import scrub, knowledge_links, prune_permissions


def test_selected_repo_and_paper_copy_actual_content(tmp_path):
    from management_portal.distribution.selection import resource_file_scope
    from management_portal.distribution.engineering import copy_content
    repo = tmp_path / 'checkout'
    repo.mkdir()
    (repo / 'program.py').write_text('print("ready")\n')
    (repo / '.git').mkdir()
    (repo / '.git/config').write_text('private remote')
    record = {'resource_type': 'repo', 'source': {'path': ''}, 'attributes': {'canonical_checkout': str(repo), 'project_ids': ['demo']}}
    item = resource_file_scope('repo_0123456789ab', record)
    assert item['target'] == 'data/projects/demo/codes/repo_0123456789ab'
    target = tmp_path / 'export' / item['target']
    copy_content(item['source'], target, selected=set())
    assert (target / 'program.py').read_text() == 'print("ready")\n'
    assert not (target / '.git').exists()
    record['attributes']['canonical_checkout'] = str(tmp_path / 'missing')
    with pytest.raises(ValueError, match='canonical checkout'):
        resource_file_scope('repo_0123456789ab', record)
    paper = tmp_path / 'paper'
    paper.mkdir()
    (paper / 'manifest.json').write_text('{"id":"paper_0123456789ab"}')
    (paper / 'paper.pdf').write_bytes(b'%PDF-1.7\n\xff')
    item = resource_file_scope('paper_0123456789ab', {'resource_type': 'paper', 'source': {'path': str(paper / 'manifest.json')}})
    assert item['target'] == 'data/papers/items/selected/paper_0123456789ab'
    target = tmp_path / 'export' / item['target']
    copy_content(item['source'], target, selected=set(), knowledge=True)
    assert (target / 'paper.pdf').read_bytes() == (paper / 'paper.pdf').read_bytes()
    assert (target / 'manifest.json').is_file()


def test_configs_snapshots_and_request_identity():
    store = ReleaseStore()
    config = store.save_config(config_id='release A', name="release A", snapshot={"notes": "原始自然语言", "source": "Dev"}, actor="viewer")
    args = dict(actor="viewer", config_id=config["config_id"], request_key="once", mode="full_test", tau_validation=True)
    first = store.create_run(**args)
    store.save_config(name="release A changed", snapshot={"notes": "changed"}, actor="viewer", config_id=config["config_id"])
    assert store.create_run(**args)["run_id"] == first["run_id"]
    assert store.get_run(first["run_id"])["snapshot"]["notes"] == "原始自然语言"
    assert store.create_run(**{**args, "request_key": "again"})["run_id"] != first["run_id"]
    with pytest.raises(ValueError, match="different"):
        store.create_run(**{**args, "mode": "publish"})
    latest = store.save_config(name="current", snapshot={}, actor="viewer", config_id=config["config_id"])
    assert "revision" not in latest
    assert store.get_config(config["config_id"])["name"] == "current"
    assert first["supervisor_resident_id"] == "resident_cccccccccccc"
    assert first["tau_validation"] is True


def test_full_test_requires_supervision_and_behavior():
    store = ReleaseStore()
    run = store.create_run(actor="viewer", request_key="evidence", mode="full_test", snapshot={}, tau_validation=True)
    evidence = {"manifest": "manifest.json", "checks_passed": True}
    with pytest.raises(ValueError, match="supervisor"):
        store.report(run["run_id"], state="succeeded", stage="checks", evidence=evidence, expected_revision=1)
    evidence.update(supervisor_resident_id=run["supervisor_resident_id"], instance_url="http://localhost:9876", behavior_evidence=["selected repo read"])
    with pytest.raises(ValueError, match="TAU"):
        store.report(run["run_id"], state="succeeded", stage="checks", evidence=evidence, expected_revision=1)
    evidence["tau_report"] = {"process": {"status": "completed"}, "issues": [], "performance": [],
                              "evidence_gaps": ["截图和耗时未记录"]}
    assert store.report(run["run_id"], state="succeeded", stage="checks", evidence=evidence, expected_revision=1)["state"] == "succeeded"


def test_full_test_preserves_usage_report_without_automatic_tau_verdict():
    store = ReleaseStore()
    run = store.create_run(actor="viewer", request_key="usage-report", mode="full_test", snapshot={}, tau_validation=True)
    report = {"process": {"status": "blocked", "stopped_at": "保存", "reason": "页面未恢复"},
              "issues": [{"category": "product", "severity": "blocking", "step": "保存", "symptom": "页面未恢复"}],
              "performance": [], "evidence_gaps": "截图未记录"}
    evidence = {"manifest": "manifest.json", "checks_passed": True,
                "supervisor_resident_id": run["supervisor_resident_id"], "instance_url": "http://localhost:9876",
                "behavior_evidence": ["installed behavior reviewed"], "tau_report": report}
    result = store.report(run["run_id"], state="succeeded", stage="checks", evidence=evidence, expected_revision=1)
    assert result["state"] == "succeeded"
    assert result["result"]["tau_report"]["process"]["status"] == "blocked"
    assert result["result"]["tau_report"]["evidence_gaps"] == ["截图未记录"]


def test_client_identity_survives_repeat_saves():
    from management_portal.distribution.api import save_configuration
    store = ReleaseStore()
    args = dict(name='saved once', snapshot={'notes': 'exact text'}, config_id='from-client')
    assert save_configuration(args, 'reader') == {'config_id': 'from-client', 'name': 'saved once'}
    save_configuration({**args, 'name': 'edited'}, 'reader')
    assert [r['name'] for r in store.list_configs()] == ['edited']


def test_generation_failure_is_durable_outside_generation_lock(monkeypatch, tmp_path):
    from contextlib import contextmanager
    from management_portal.distribution import service, database as source_db, selection
    store = ReleaseStore()
    run = store.create_run(actor='reader', request_key='failing-generation', mode='publish', snapshot={'source':'Dev','destination':str(tmp_path / 'output')})
    @contextmanager
    def broken_source():
        def dump(*args, **kwargs):
            raise ValueError('controlled export failure')
        yield SimpleNamespace(dump=dump, prepare_references=lambda *args: {})
    monkeypatch.setattr(source_db, 'read_snapshot', broken_source)
    monkeypatch.setattr(selection, 'resolve', lambda *args, **kwargs: {'unresolved':[], 'tables':{}, 'path_mappings':[]})
    monkeypatch.setattr(service, 'source_root', lambda _: tmp_path)
    with pytest.raises(ValueError, match='controlled export'):
        service.generate_run(run['run_id'])
    saved = store.get_run(run['run_id'])
    assert saved['state'] == 'failed' and saved['result']['error_type'] == 'ValueError'
    assert [stage['stage'] for stage in saved['stages']] == ['generation', 'generation']


def test_generation_attempt_receipt_retry_does_not_rewrite_artifact(tmp_path):
    from management_portal.distribution.service import generate_run
    from management_portal.distribution.engineering import checksum
    store = ReleaseStore()
    snapshot = {'source':str(tmp_path), 'destination':str(tmp_path / 'output')}
    run = store.create_run(actor='reader', request_key='attempt-receipt', mode='publish', snapshot=snapshot)
    package = tmp_path / 'output' / (run['run_id'] + '.attempt-2')
    package.mkdir(parents=True)
    manifest = package / 'manifest.json'
    manifest.write_text(json.dumps({'run_id':run['run_id'], 'selection_sha256':digest(run['snapshot']),'inventory':[]}))
    before = checksum(manifest)
    first = generate_run(run['run_id'], attempt=2)
    second = generate_run(run['run_id'], attempt=2)
    assert first['revision'] == second['revision'] and first['result']['manifest_sha256'] == before
    assert checksum(manifest) == before


def test_target_intent_and_installation_support_are_separate():
    from management_common.distribution.targets import resolve_targets, preflight_manifest
    snapshot = {'notes': 'legacy unchanged'}
    legacy = resolve_targets(snapshot, ['projects'])
    assert legacy['target_resolution'] == 'legacy-effective-linux' and 'target_platforms' not in snapshot
    saved = ReleaseStore().save_config(config_id='cross platform', name='cross platform', actor='reader', snapshot={'target_platforms':['windows','linux','windows']})
    assert saved['snapshot']['target_platforms'] == ['windows', 'linux']
    resolved = resolve_targets(saved['snapshot'])
    assert resolved['installable'] and not resolved['capability_gaps']
    assert all(row['verification'] == 'not_run' for row in resolved['support_matrix'])
    assert preflight_manifest(resolved, host={'platform':'windows','architecture':'x86_64','os_version':'test'})['ok']
    assert not preflight_manifest(legacy, host={'platform':'macos','architecture':'aarch64','os_version':'test'})['ok']
    host = {'platform':'linux','architecture':'x86_64','os_version':'test'}
    assert preflight_manifest(legacy, host=host)['ok']
    assert not preflight_manifest({**legacy,'architecture_constraints':{'linux':['aarch64']}}, host=host)['ok']
    assert not preflight_manifest({**legacy,'dependency_requirements':[{'platform':'linux','names':['Python']}]}, host=host)['ok']
    unknown = ReleaseStore().save_config(config_id='future platform', name='future platform', actor='reader', snapshot={'target_platforms':['future-os','linux']})
    assert unknown['snapshot']['target_platforms'] == ['future-os','linux']
    unavailable = resolve_targets(unknown['snapshot'])
    assert not unavailable['installable']
    assert any(g['platform'] == 'future-os' and g['implementation'] == 'unsupported' for g in unavailable['capability_gaps'])
    with pytest.raises(ValueError):
        ReleaseStore().save_config(config_id='invalid', name='invalid',actor='reader',snapshot={'target_platforms':[]})


def test_history_control_states_cannot_replay():
    from management_portal.distribution.history import freeze
    source = {('society','resident_mailbox'): [{'resident_id':'r','message_id':'m'}],
              ('society','conversation_input_states'): [{'resident_id':'r','state':'queued'}],
              ('society','conversation_states'): [{'resident_id':'r','state_json':{'working':True}}],
              ('society','trigger_path_work'): [{'trigger_path_id':'p', 'checkpoint_json':{'revision':4,'result':{'error':'partial'}}}],
              ('society','trigger_paths'): [{'trigger_path_id':'p','status':'active', 'finished_at':None}],
              ('society','trigger_path_steps'): [{'status':'waiting', 'finished_at':None}],
              ('society','resident_sessions'): [{'resident_id':'r','session_json':{'account_id':'source'}}],
              ('society','lineage_nodes'): [{'node_id':'timer','lineage_id':'l','node_type':'event_source'}]}
    source['portal_ui', 'conversation_states'] = [{'actor': 'reader', 'conversation_key': 'r', 'read_position': 7}]
    frozen, archive, evidence = freeze(source)
    assert frozen['portal_ui', 'conversation_states'] == source['portal_ui', 'conversation_states']
    assert not any(row['source_schema'] == 'portal_ui' for row in archive)
    assert source['society','conversation_input_states'][0]['state'] == 'queued'
    assert not frozen['society','resident_mailbox'] and not frozen['society','resident_sessions']
    assert frozen['society','conversation_input_states'][0]['state'] == 'cancelled'
    assert frozen['society','lineage_program_work'][0]['payload'] == {'paused': True}
    assert evidence['archived_control_rows'] == 7
    assert frozen['society','trigger_path_work'] == []
    assert frozen['society','trigger_paths'][0]['status'] == 'cancelled'
    assert frozen['society','trigger_paths'][0]['revision'] == 5
    assert frozen['society','trigger_paths'][0]['result_json'] == {'error':'partial'}
    assert frozen['society','trigger_path_steps'][0]['finished_at'] is not None
    assert scrub(archive[0]['row'])['session_json'] == {}


def test_copy_anonymization_and_dangling_permissions():
    resident = "resident_123456789abc"
    value = {"sender_id": "human", "nested": {"sender_id": resident, "password": "private"}, "description": "coding", "backend_route_id": "source-account"}
    cleaned = scrub(value)
    assert cleaned == {"sender_id": "tfi-exported-user", "nested": {"sender_id": resident}, "description": "coding"}
    assert value["sender_id"] == "human"
    text = "---\nlinks:\n  related: [decision_111111111111, decision_222222222222]\n---\n[keep](decision_111111111111) [omit](decision_222222222222)"
    result = knowledge_links(text, {"decision_111111111111"})
    assert "decision_222222222222" not in result and "[keep](/r/decision_111111111111)" in result
    nodes = [{"scheme_id": "s", "tree": tree, "id": identity, "parent": "", "kind": "resident" if tree == "p" else ""}
             for tree, identity in (("p", resident), ("a", "@viewer"), ("r", "repo_111111111111"), ("r", "repo_222222222222"))]
    entries = [{"scheme_id": "s", "p_node": resident, "a_node": "@viewer", "r_node": "repo_" + suffix} for suffix in ("111111111111", "222222222222")]
    result = prune_permissions({"scheme_nodes": nodes, "scheme_entries": entries}, {resident, "repo_111111111111"})
    assert len(result["scheme_entries"]) == 1
    assert result["scheme_entries"][0]["r_node"] == "repo_111111111111"


def test_source_declarations_preserve_actor_and_credential_schema_fields(tmp_path):
    from management_portal.distribution.engineering import copy_content
    from management_portal.distribution.sanitize import ACCOUNT_FIELDS
    source = tmp_path / 'source'
    source.mkdir()
    declaration = {'type': 'user', 'title': {'en': 'User'},
                   'actor': {'kind': 'user', 'name': 'actor', 'title': {'en': 'Actor'}},
                   'properties': {key: {'type': 'string', 'title': {'en': key}}
                                  for key in [*sorted(ACCOUNT_FIELDS), 'password', 'secret', 'api_key', 'auth_json', 'session_token']},
                   'path': '/selected/source/schema.json', 'example': 'sk-' + 'a' * 32}
    original = json.dumps(declaration)
    (source / 'schema.json').write_text(original)
    (source / 'auth.json').write_text('{"secret":"must not be copied"}')
    target = tmp_path / 'copy'
    copy_content(source, target, selected=set(), mappings=[('/selected/source', '${code_root}')], anonymize=False)
    exported = json.loads((target / 'schema.json').read_text())
    assert exported['type'] == 'user' and exported['title'] == declaration['title']
    assert exported['actor'] == declaration['actor']
    assert exported['properties'] == declaration['properties']
    assert exported['path'] == '${code_root}/schema.json'
    assert exported['example'] == '[removed source credential]'
    assert not (target / 'auth.json').exists()
    assert (source / 'schema.json').read_text() == original
    # The same names in real data remain identity/authentication fields.
    history = {'sender': {'type': 'user', 'id': 'old-human', 'title': 'Old name'},
               'actor_ref': 'old-human', 'provider_account_id': 'old-account', 'password': 'private',
               'resident': {'actor_ref': 'resident_111111111111'}}
    (source / 'history.json').write_text(json.dumps(history))
    copy_content(source / 'history.json', target / 'history.json', selected=set())
    anonymized = json.loads((target / 'history.json').read_text())
    assert anonymized['sender']['id'] == anonymized['actor_ref'] == 'tfi-exported-user'
    assert anonymized['sender']['title'] == 'TFI portal'
    assert 'provider_account_id' not in anonymized and 'password' not in anonymized
    assert anonymized['resident']['actor_ref'] == 'resident_111111111111'


def test_engineering_real_content_no_history_or_auth(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    for filename in ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md", "scripts/install_tfi_release", "scripts/tfi_release_install.py", "nested/manifest.json"):
        target = source / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{}" if filename.endswith(".json") else "test content\n")
    (source / "scripts/build_frontend_assets.py").write_text("# fixture asset build\n")
    registry = Path(__file__).resolve().parents[3] / 'config/resource-types'
    import shutil
    shutil.copytree(registry, source / 'config/resource-types')
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "hello.py").write_text("print('selected code')\n")
    (repo / ".git").mkdir()
    (repo / ".git/history").write_text("private history")
    (repo / ".env").write_text("PRIVATE=secret")
    target = tmp_path / "package"
    resolved = {"selected_ids": ["repo_111111111111"], "unresolved": [], "features": [],
                "lineage_options": {"lineage_111111111111": {"history": True, "workspace": {"own_outputs": False, "extra_bindings": "exclude"}}},
                "files": [{"source": str(repo), "target": "data/projects/example/codes/repo_111111111111"}],
                "generated_files": {"data/lineages/lineage_111111111111/residents/resident_111111111111/workspace/.tfi-workspace": "owned"}}
    manifest = generate(source_root=source, destination=target, snapshot={"source": "Dev"}, resolved=resolved,
                        database_sql="-- selected database\n", run_id="run-local", supervisor_resident_id="resident_cccccccccccc")
    assert (target / "data/projects/example/codes/repo_111111111111/hello.py").read_text() == "print('selected code')\n"
    assert not list(target.rglob(".git")) and not list(target.rglob(".env"))
    assert any(item["path"] == "code/nested/manifest.json" for item in manifest["inventory"])
    from management_common.resource.identity import ResourceTypeRegistry
    exported = ResourceTypeRegistry(target / 'code/config/resource-types').declarations
    original = ResourceTypeRegistry(source / "config/resource-types").declarations
    assert exported == original
    assert isinstance(exported['user']['title'], dict)
    assert manifest["inventory"] == inventory(target)
    assert manifest['lineage_options'] == resolved['lineage_options']
    assert manifest['runtime_dependencies']['profiles'] == ['core']
    assert json.loads((target / 'code/config/principal-labels.json').read_text()) == {
        'user': {'tfi-exported-user': 'TFI portal'}}
    # The bundle supplies exactly the areas it has files in, as data/<area>; records use <area>:<path>.
    assert manifest["files"] == {"lineages": "data/lineages", "projects": "data/projects"}
    assert manifest["directory_mappings"] == [{"placeholder": "${code_root}", "root": "code_root", "path": "."}]
    with pytest.raises(ValueError, match="declared data area"):
        generate(source_root=source, destination=tmp_path / "bad-root",
                 snapshot={}, resolved={**resolved, "files": [{"source": str(repo), "target": "data/codes/x"}]},
                 database_sql="")
    with pytest.raises(FileExistsError):
        generate(source_root=source, destination=target, snapshot={}, resolved=resolved, database_sql="")
    with pytest.raises(ValueError, match="isolated"):
        generate(source_root=source, destination=source / "output", snapshot={}, resolved=resolved, database_sql="")


def test_release_route_does_not_require_workbench_or_release_permissions(monkeypatch):
    from management_portal.workbench import http
    monkeypatch.setattr(http, "get_service", lambda: pytest.fail("ordinary workbench permission path used"))
    from management_portal.distribution.api import save_configuration
    args = {"config_id": "selected", "name": "low privilege", "snapshot": {"notes": "keep me"}}
    with pytest.raises(ValueError, match="Unknown release operation"):
        http.post("/api/workbenches/release", {"panel": "packaging", "operation": "configs.save", "arguments": args}, "viewer")
    identity = save_configuration(args, "viewer")["config_id"]
    assert http.post("/api/workbenches/release", {"panel": "packaging", "operation": "configs.get", "arguments": {"config_id": identity}}, "viewer")["config"]["snapshot"]["notes"] == "keep me"


def test_packaging_preferences_are_separate_and_actor_scoped(monkeypatch):
    from management_portal.distribution import page
    from management_portal.workbench import http
    monkeypatch.setattr(http, 'get_service', lambda: pytest.fail('ordinary permission path used'))
    def context(actor, app_id=''):
        if app_id not in {'', 'active-development'}:
            raise PermissionError('wrong workbench')
        return {'workbench_id': 'active-development', 'release_scope': 'packaging'}
    monkeypatch.setattr(page, 'context', context)
    assert http.get('/api/workbenches/native', {'name':['development'], 'panel':['packaging']}, 'reader')['workbench']['release_scope'] == 'packaging'
    value = {'pending': 'x' * 70_000}
    assert http.post('/api/workbenches/state', {'id':'active-development','panel':'packaging','value':value}, 'reader') == value
    assert http.get('/api/workbenches/state', {'id':['active-development'],'panel':['packaging']}, 'reader') == value
    assert http.get('/api/workbenches/state', {'id':['active-development'],'panel':['packaging']}, 'different-reader') == {}
    with pytest.raises(PermissionError):
        http.post('/api/workbenches/state', {'id':'other-app','panel':'packaging','value':{}}, 'reader')


def test_candidate_times_and_platform_catalog_are_json_safe(monkeypatch):
    from datetime import datetime, timezone
    from contextlib import contextmanager
    from management_portal.distribution import candidates, api, permissions
    timestamp = datetime(2026, 10, 19, 1, 2, 3, tzinfo=timezone.utc)
    def rows(schema, table, **kwargs):
        if table == 'schemes':
            return [{'scheme_id': 'scheme-1', 'document': {'title': 'selected', 'created_at': timestamp}}]
        return [{'created_at': timestamp, 'nested': [{'expires_at': timestamp}]}]
    @contextmanager
    def source():
        yield SimpleNamespace(read_index=lambda: {}, rows=rows)
    monkeypatch.setattr(candidates, 'read_snapshot', source)
    # Permission candidates now use the native owner instead of snapshot rows;
    # this case checks only the shared JSON time boundary. Native reads and
    # instance paging are covered by test_distribution_permission_candidates.
    monkeypatch.setattr(permissions, 'read_candidate', lambda *_: {'updated_at': timestamp})
    for operation, args in [('ListTemplates', {}), ('GetTemplate', {'template_id': 'template-1'}), ('ListPermissionSchemes', {}), ('GetPermissionScheme', {'scheme_id': 'scheme-1'}), ('ListPermissionEntries', {'scheme_id': 'scheme-1'})]:
        result = candidates.candidate(operation, args)
        encoded = json.dumps(result, ensure_ascii=False)
        assert '2026-10-19T01:02:03Z' in encoded or operation == 'ListPermissionSchemes'
    preferred = api.dispatch('targets', {}, 'reader')
    compatible = api.dispatch('candidates', {'operation': 'release_targets'}, 'reader')
    assert preferred == compatible
    assert all('gaps' in target for target in preferred['targets'])


def test_selected_sql_is_importable_and_source_is_unchanged(monkeypatch):
    import os
    import uuid
    import psycopg
    from psycopg import sql
    from management_portal.distribution.database import read_snapshot
    namespace = "export_" + uuid.uuid4().hex[:12]
    configure_runtime(database_namespace=namespace)
    dsn = configuration().database_url
    schema = namespace + "_society"
    selected = "lineage_111111111111"
    omitted = "lineage_222222222222"
    resident = "resident_111111111111"
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
        c.execute("CREATE TABLE clear_local(secret text)")
        c.execute("CREATE TABLE omit_local(secret text)")
        c.execute("CREATE TABLE disabled_feature(secret text)")
        c.execute("CREATE VIEW disabled_feature_view AS SELECT * FROM disabled_feature")
        c.execute("CREATE VIEW nested_feature_view AS SELECT * FROM disabled_feature_view")
        for table in ("clear_local", "omit_local"):
            c.execute(sql.SQL("INSERT INTO {} VALUES ('private-policy-fixture')").format(sql.Identifier(table)))
        c.execute("CREATE TABLE lineages(lineage_id text PRIMARY KEY,title text,created_by text)")
        c.execute("CREATE TABLE lineage_nodes(node_id text PRIMARY KEY,lineage_id text REFERENCES lineages,node_type text)")
        c.execute("CREATE TABLE residents(resident_id text PRIMARY KEY,title text,created_by text)")
        c.execute("CREATE TABLE conversation_input_states(resident_id text REFERENCES residents,message_id text PRIMARY KEY,sender_id text)")
        c.execute("INSERT INTO lineages VALUES(%s,'chosen','source human'),(%s,'omitted','source human')", (selected, omitted))
        c.execute("INSERT INTO lineage_nodes VALUES(%s,%s,'resident')", (resident, selected))
        c.execute("INSERT INTO residents VALUES(%s,'agent','source human')", (resident,))
        c.execute("INSERT INTO conversation_input_states VALUES(%s,'message-1','source human')", (resident,))
        c.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(namespace + '_agent')))
        c.execute(sql.SQL('SET search_path TO {}').format(sql.Identifier(namespace + '_agent')))
        c.execute('CREATE TABLE chat_actor_activity(sequence_id text,actor text,latest_at timestamptz,PRIMARY KEY(sequence_id,actor))')
        c.execute("INSERT INTO chat_actor_activity VALUES('s','human-a','2026-01-02'),('s','human-b','2026-01-03'),('s',%s,'2026-01-01')", (resident,))
        c.execute('CREATE TABLE chat_message_positions(message_id text PRIMARY KEY,actor_ref text,recipient_users text[])')
        c.execute("INSERT INTO chat_message_positions VALUES('m1','human-a',ARRAY['human-b']),('m2',%s,ARRAY['human-a'])", (resident,))
        c.execute('CREATE TABLE payloads(payload_ref text PRIMARY KEY,body bytea,sha256 text,byte_length bigint)')
        c.execute("INSERT INTO payloads VALUES('p',%s,'old',1)", (json.dumps({'actor_ref':'human-a','recipient_users':['human-b'], 'kind':{'type':'structured'}}).encode(),))
        c.execute('CREATE TABLE provider_sessions(provider_session_ref text PRIMARY KEY)')
        c.execute('CREATE TABLE executions(execution_id text PRIMARY KEY,provider_session_ref text REFERENCES provider_sessions)')
        c.execute("INSERT INTO provider_sessions VALUES('source-session')")
        c.execute("INSERT INTO executions VALUES('historical-execution','source-session')")
    with read_snapshot() as source:
        # Reduced synthetic schema: exercise the selection and portable reader contract.
        source._read_structure_rows = lambda name, predicates: source.rows("society", name, predicates=predicates)
        definitions = source.definition_rows({selected})
        assert [row["lineage_id"] for row in definitions[("society", "lineages")]] == [selected]
        history = source.historical_rows({resident}, {selected})
        assert len(history[("society", "conversation_input_states")]) == 1
        selected_rows = {**definitions, **history, **{('agent', name): source.rows('agent', name)
                              for name in ['chat_actor_activity','chat_message_positions','payloads','executions']}}
        from management_common.state.registry import Table
        policies = source.export_policies()
        for table, policy in (("clear_local", "clear"), ("omit_local", "omit")):
            policies["society", table] = Table("society." + table, "runtime", policy)
            selected_rows["society", table] = source.rows("society", table)
        monkeypatch.setattr(source, "export_policies", lambda: policies)
        archived_private = {"secret": "disabled-feature-private"}
        selected_rows["society", "disabled_feature"] = [archived_private]
        archive = []
        report = source.prepare_references(selected_rows, archive)
        assert not report['missing_foreign_keys'] and len(archive) == 1
        archive.append({"source_schema": "society", "source_table": "disabled_feature", "row": archived_private})
        # Live retry intents must not resume on the recipient of a portable export,
        # even when a previously frozen selection explicitly supplies such a row.
        for schema_name, table_name in [("society", "resident_terminal_outbox"),
                                        ("society", "society_followups"), ("business_tasks", "tasks")]:
            pending = {"task_id": "source-only-pending-" + table_name}
            selected_rows[schema_name, table_name] = [pending]
            archive.append({"source_schema": schema_name, "source_table": table_name, "row": pending})
        script = source.dump(selected_rows, frozen_history=archive)
        assert "source-only-pending-" not in script and "private-policy-fixture" not in script
        from scripts.tfi_seed_selection import inserts
        historical = [row for _, _, table, row in inserts(script) if table == ('distribution_history', 'records')]
        assert [row['source_table'] for row in historical] == ['executions']
    assert "source human" not in script and omitted not in script
    with psycopg.connect(dsn, autocommit=True) as c:
        # Unnamespaced schemas below exist only on this disposable pytest server.
        c.execute(script)
        assert c.execute("SELECT count(*) FROM society.clear_local").fetchone() == (0,)
        assert c.execute("SELECT to_regclass('society.omit_local')").fetchone() == (None,)
        assert c.execute("SELECT to_regclass('society.disabled_feature'), "
                         "to_regclass('society.nested_feature_view')").fetchone() == (None, None)
        assert not c.execute("SELECT 1 FROM distribution_history.records WHERE source_table='disabled_feature'").fetchone()
        assert c.execute("SELECT sender_id FROM society.conversation_input_states").fetchone()[0] == "tfi-exported-user"
        activity = c.execute('SELECT actor,latest_at::text FROM agent.chat_actor_activity ORDER BY actor').fetchall()
        assert len(activity) == 2
        actors = dict(activity)
        assert actors['tfi-exported-user'].startswith('2026-01-03')
        assert resident in actors
        assert c.execute('SELECT count(*) FROM agent.chat_message_positions').fetchone()[0] == 2
        assert c.execute("SELECT recipient_users FROM agent.chat_message_positions WHERE message_id='m1'").fetchone()[0] == ['tfi-exported-user']
        payload = json.loads(bytes(c.execute('SELECT body FROM agent.payloads').fetchone()[0]))
        assert payload['actor_ref'] == 'tfi-exported-user' and payload['recipient_users'] == ['tfi-exported-user']
        assert c.execute('SELECT provider_session_ref FROM agent.executions').fetchone()[0] is None
        assert c.execute('SELECT count(*) FROM agent.executions').fetchone()[0] == 1
        assert c.execute(sql.SQL("SELECT created_by FROM {}.lineages WHERE lineage_id=%s").format(sql.Identifier(schema)), (selected,)).fetchone()[0] == "source human"
        c.execute("DROP SCHEMA society CASCADE")
        c.execute('DROP SCHEMA agent CASCADE')
        c.execute('DROP SCHEMA distribution_history CASCADE')
        c.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(namespace + '_agent')))
        c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_new_run_uses_current_configuration_and_old_receipt_keeps_snapshot(monkeypatch):
    store = ReleaseStore()
    config = store.save_config(config_id='reviewed', actor='cas-publisher', name='reviewed', snapshot={'notes': 'reviewed'})
    args = dict(actor='cas-publisher', request_key='reviewed-run', mode='publish',
                config_id=config['config_id'])
    run = store.create_run(**args)
    store.save_config(actor='cas-publisher', name='changed', snapshot={'notes': 'changed'},
                      config_id=config['config_id'])
    assert store.create_run(**args)['run_id'] == run['run_id']
    current = store.create_run(**{**args, 'request_key': 'new-run'})
    assert current['snapshot']['notes'] == 'changed'
    assert 'configuration_revision' not in current['provenance']
    assert store.get_run(run['run_id'])['snapshot']['notes'] == 'reviewed'
    assert len(store.list_runs(config['config_id'])) == 2
    # Already frozen old requests retain their original payload and retry contract.
    frozen = store.create_run(**{**args, 'request_key': 'legacy-frozen', 'snapshot': config['snapshot']})
    assert frozen['snapshot']['notes'] == 'reviewed'
    assert store.create_run(**{**args, 'request_key': 'legacy-frozen', 'snapshot': config['snapshot']})['run_id'] == frozen['run_id']
    from management_portal.distribution import team
    settings = {"facade_resident_id": None}
    monkeypatch.setattr(team, "read_site_config", lambda: {"deployment": {"distribution": settings}})
    with pytest.raises(ValueError, match="deployment.distribution.facade_resident_id"):
        store.create_run(**{**args, "request_key": "invalid-team"})
    assert store.create_run(**args)["run_id"] == run["run_id"]


def test_existing_configuration_migrates_to_current_content_without_changing_runs():
    from management_portal.distribution.api import dispatch
    store = ReleaseStore()
    config = store.save_config(config_id='v0.7', actor='current-content', name='v0.7', snapshot={'notes': 'saved'})
    run = store.create_run(actor='current-content', request_key='before-migration', mode='publish', config_id=config['config_id'])
    db = database()
    with db.transaction() as c:
        c.execute("ALTER TABLE configurations ADD COLUMN revision BIGINT NOT NULL DEFAULT 4")
    db.install()
    assert store.get_config(config['config_id']) == config
    assert 'revision' not in store.list_configs()[0]
    assert store.get_run(run['run_id'])['snapshot'] == run['snapshot']
    updated = store.save_config(actor='current-content', name='v0.7', config_id=config['config_id'],
                                snapshot={'notes': 'latest'})
    assert updated['snapshot']['notes'] == 'latest'
    assert 'revision' not in updated
    assert len(store.list_configs()) == 1
    assert store.get_run(run['run_id'])['snapshot']['notes'] == 'saved'


from tests.support.lineage_primitives_test_support import primitive_store  # noqa: E402, F401


@pytest.mark.isolated_storage_shape
def test_public_archive_restores_empty_receipts_without_legacy_guards():
    import uuid

    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    from management_common.portal.database import portal_database, portal_database_url
    from management_portal.distribution.database import read_snapshot
    from management_portal.hatg.store import ExecutionStore
    from tests.support.runtime_configuration_support import configured_runtime

    namespace = "guard_export_" + uuid.uuid4().hex[:12]
    with configured_runtime(database_namespace=namespace):
        db = portal_database(schema="society")
        try:
            ExecutionStore(db).install()
            with db.transaction() as conn:
                conn.execute("""INSERT INTO instruction_executions(instruction_id,caller,instruction,request_key,
                    status,created_at,updated_at,scope_kind,scope_id,entry,fingerprint,references_json,error_json)
                    VALUES ('private-fence','','','private-key','expired',now(),now(),'','','','','null','null')""")
            with read_snapshot() as source:
                archive = source.dump({("society", "instruction_executions"):
                                       source.rows("society", "instruction_executions")})
        finally:
            db.close()
    assert "private-fence" not in archive and "private-key" not in archive
    dsn = portal_database_url()
    target_name = "guard_restore_" + uuid.uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(target_name)))
        try:
            with psycopg.connect(make_conninfo(dsn, dbname=target_name)) as target:
                target.execute(archive)
                assert target.execute("SELECT inhparent=to_regclass(%s) FROM pg_inherits "
                                      "WHERE inhrelid=to_regclass(%s)",
                                      ("instruction_receipts.instruction_executions",
                                       "society.instruction_executions")).fetchone() == (True,)
                assert target.execute("SELECT count(*) FROM instruction_receipts.instruction_executions").fetchone() == (0,)
                assert target.execute("SELECT to_regclass('instruction_receipts.instruction_retry_guards'), "
                                      "to_regclass('society.instruction_retry_guards')").fetchone() == (None, None)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(target_name)))


@pytest.mark.parametrize("legacy", [False, True], ids=["current", "legacy"])
def test_default_archive_restores_and_rebuilds_directory_guards(primitive_store, tmp_path, monkeypatch, legacy):
    """Restore the default archive into a separate empty target, then run the offline guard installer."""
    import os
    from uuid import uuid4

    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    from management_common.directory import dependencies
    from management_common.portal.database import _database_schema, portal_database
    from management_portal.distribution import archive_sql
    from management_portal.distribution.database import read_snapshot
    from management_portal.society_service.lineage import lifecycle
    from scripts import tfi_release_install as installer
    from scripts.tfi_release_initialization import initialize_directory_dependencies
    from tests.support.lineage_primitives_test_support import ACTOR, WORK_A, WORK_B, _worker
    from tests.support.runtime_configuration_support import configured_runtime

    source_dsn = configuration().database_url
    source_directory = _database_schema("directory_lifecycle")
    assert source_directory != "directory_lifecycle"
    selected = lifecycle.create_lineage({'title': 'Chosen', 'nodes': [_worker(WORK_A)], 'edges': []}, ACTOR)['lineage_id']
    sibling = lifecycle.create_lineage({'title': 'Omitted', 'nodes': [_worker(WORK_B)], 'edges': []}, ACTOR)['lineage_id']
    directory = portal_database(schema="directory_lifecycle")
    with directory.transaction() as connection:
        if legacy:
            # Historical pg_dump contains the pre-retirement cross-schema DDL.
            connection.execute(sql.SQL("CREATE FUNCTION {}.fence_lineages() RETURNS trigger "
                                       "LANGUAGE plpgsql AS $$BEGIN RETURN NEW; END$$").format(sql.Identifier(source_directory)))
            connection.execute(sql.SQL("CREATE TRIGGER directory_writer_fence AFTER INSERT OR UPDATE ON {}.lineages "
                                       "FOR EACH ROW EXECUTE FUNCTION {}.fence_lineages()").format(
                sql.Identifier(_database_schema('society')), sql.Identifier(source_directory)))
        dependencies.prepare_write(connection)
        connection.execute("INSERT INTO path_reservations(operation_id,location,purpose) VALUES "
                           "('private-source-claim','/private-source-only','cleanup')")

    with read_snapshot() as source:
        rows = source.definition_rows({selected})
        workspace_ids = {row['owned_workspace_id'] for row in rows['society', 'residents']}
        rows['workspace', 'workspaces'] = source.rows('workspace', 'workspaces', predicates={'workspace_id': workspace_ids})
        source.prepare_references(rows, [])
        if legacy:
            # Pre-fix pg_dump behavior with the actual source trigger catalog.
            with monkeypatch.context() as patch:
                patch.setattr(archive_sql, 'rebuilt_trigger_oids', lambda *_: set())
                patch.setattr('management_portal.distribution.database._archive_pre_data', lambda text: text)
                archive = source.dump(rows)
        else:
            archive = source.dump(rows)
    assert selected in archive and sibling not in archive and WORK_B not in archive
    assert 'private-source-claim' not in archive and 'private-source-only' not in archive
    assert 'CREATE SCHEMA directory_lifecycle;' not in archive
    assert ('CREATE TRIGGER directory_writer_fence' in archive) is legacy
    assert ('CREATE TRIGGER directory_dependency_guard' in archive) is legacy
    assert 'CREATE TRIGGER workspace_binding_active_v3' in archive
    assert 'CREATE TRIGGER workspace_binding_active_v2' not in archive

    seed = tmp_path / 'seed.sql'
    seed.write_text(archive, encoding='utf-8')
    target_sql = tmp_path / 'target.sql'
    installer.materialize_database_sql(tmp_path, {'database': {'path': 'seed.sql'}}, target_sql)
    assert seed.read_text(encoding='utf-8') == archive
    prepared = target_sql.read_text(encoding='utf-8')
    assert source_directory not in prepared
    assert 'CREATE TRIGGER directory_writer_fence' not in prepared
    assert 'CREATE TRIGGER directory_dependency_guard' not in prepared

    name = 'archive_restore_' + uuid4().hex
    endpoint = conninfo_to_dict(source_dsn)
    target_dsn = make_conninfo(source_dsn, dbname=name)
    postgres_bin = Path(os.environ['PORTAL_TEST_POSTGRES_BIN'])
    monkeypatch.setattr(installer, 'DATABASE_NAME', name)
    monkeypatch.setattr(installer, 'postgres_environment', lambda _: dict(os.environ))
    monkeypatch.setattr(installer, 'database_command', lambda _, tool, *args: [
        str(postgres_bin / installer.native_tool(tool)), '-h', endpoint['host'], '-p', endpoint['port'],
        '-U', endpoint['user'], *args,
    ])
    instance = SimpleNamespace(directory=lambda _: tmp_path)
    with psycopg.connect(source_dsn, autocommit=True) as admin:
        def drop_target():
            admin.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name)))

        try:
            if legacy:
                with pytest.raises(RuntimeError, match='psql exited'):
                    installer.import_database(instance, seed)
                error = (tmp_path / 'command-error.log').read_text(encoding='utf-8')
                assert source_directory in error and 'does not exist' in error
                print('Original restore failure:', error.splitlines()[-1])
                with psycopg.connect(target_dsn) as target:
                    assert target.execute("SELECT to_regnamespace('society')").fetchone() == (None,)
                drop_target()
            installer.import_database(instance, target_sql)
            with configured_runtime(database_url=target_dsn, database_namespace=''):
                with psycopg.connect(target_dsn, autocommit=True) as target:
                    assert target.execute("SELECT to_regnamespace('directory_lifecycle')").fetchone() == (None,)
                    assert target.execute("SELECT to_regclass('resource_registry.deleted_identities')").fetchone() == (None,)
                    for table in ('lineages', 'residents'):
                        assert target.execute(sql.SQL('SELECT directory_json FROM society.{}').format(
                            sql.Identifier(table))).fetchall() == [(None,)]
                    with target.transaction():
                        assert initialize_directory_dependencies(target)['entries'] > 0
                    assert target.execute("SELECT count(*) FROM resource_registry.deleted_identities").fetchone()[0] == 0
                    for table, owner in [('lineages', selected), ('residents', WORK_A)]:
                        assert target.execute(sql.SQL("SELECT directory_json->>'owner_id' FROM society.{}").format(
                            sql.Identifier(table))).fetchone()[0] == owner
                    assert target.execute("SELECT ready FROM directory_lifecycle.directory_dependency_state").fetchone()[0]
                    assert target.execute("SELECT count(*) FROM directory_lifecycle.path_reservations").fetchone()[0] == 0
                    assert target.execute('SELECT lineage_id FROM society.lineages').fetchall()[0][0] == selected
                    assert target.execute('SELECT resident_id FROM society.residents').fetchall()[0][0] == WORK_A
                    assert target.execute("""
                        SELECT count(*) FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
                        WHERE p.pronamespace='directory_lifecycle'::regnamespace AND NOT t.tgisinternal
                        AND t.tgname='directory_writer_fence'
                    """).fetchone()[0] == 0
                    for collection, table in [('article','article_registration_records'), ('report','report_records')]:
                        assert target.execute("SELECT count(*) FROM pg_trigger WHERE tgrelid=to_regclass(%s) AND tgname='directory_dependency_guard'", ('resource_registry.'+table,)).fetchone()[0] == 1
                        with pytest.raises(psycopg.errors.RaiseException, match='Directory dependency writer upgrade required'):
                            target.execute(sql.SQL("INSERT INTO resource_registry.{}(collection,document_id,revision,document_json) VALUES (%s,'raw-write',1,'{}')").format(sql.Identifier(table),sql.SQL('{}')), (collection,))
                    with pytest.raises(psycopg.errors.RaiseException, match='Directory dependency writer upgrade required'):
                        target.execute("UPDATE workspace.workspaces SET path='/invalid-raw-write'")
                    assert target.execute("SELECT count(*) FROM directory_lifecycle.directory_dependencies "
                                          "WHERE kind='identity' AND object_id=owner_id AND object_id=ANY(%s)",
                                          ([selected,WORK_A],)).fetchone()[0] == 2
                    functions = target.execute("""
                        SELECT prosrc FROM pg_proc WHERE pronamespace='society'::regnamespace
                        AND proname IN ('workspace_binding_active_v3','workspace_binding_move_v3')
                    """).fetchall()
                    assert len(functions) == 2
                    assert all('"directory_lifecycle".cleanup:paths' in row[0] for row in functions)
                with psycopg.connect(target_dsn) as blocker, psycopg.connect(target_dsn) as writer:
                    blocker.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                                    ('"directory_lifecycle".cleanup:paths',))
                    with pytest.raises(psycopg.errors.SerializationFailure, match='Concurrent Workspace binding decision'):
                        writer.execute("""
                            INSERT INTO society.resident_workspace_bindings
                            SELECT resident_id, owned_workspace_id, 'fixture' FROM society.residents
                        """)
                    writer.rollback()
                with psycopg.connect(target_dsn) as writer:
                    workspace_id = writer.execute(
                        "SELECT owned_workspace_id FROM society.residents WHERE resident_id=%s", (WORK_A,)
                    ).fetchone()[0]

                    def bind(candidate_id):
                        writer.execute("INSERT INTO society.resident_workspace_bindings(resident_id,workspace_id,purpose) "
                                       "VALUES (%s,%s,'fixture')", (WORK_A, candidate_id))

                    bind(workspace_id)
                    writer.rollback()
                    writer.execute("INSERT INTO society.workspace_move_scopes(operation_id,workspace_ids,relations) "
                                   "VALUES ('restore-move',%s,'{}')", ([workspace_id],))
                    with pytest.raises(psycopg.errors.CheckViolation, match='Workspace binding reserved for directory move'):
                        bind(workspace_id)
                    writer.rollback()
                    with pytest.raises(psycopg.errors.CheckViolation, match='reselect_workspace'):
                        bind('workspace_000000000bad')
                    writer.rollback()
                    writer.execute("INSERT INTO resource_registry.deleted_identities(kind,resource_id,cause) "
                                   "VALUES ('workspace',%s,'restore-test')", (workspace_id,))
                    with pytest.raises(psycopg.errors.CheckViolation, match='reselect_workspace'):
                        bind(workspace_id)
                    writer.rollback()
        finally:
            drop_target()


def test_legacy_archive_repair_only_materializes_top_level_owner_trigger_ddl():
    from management_portal.distribution.archive_sql import portable_restore_sql

    legacy = ('CREATE TRIGGER directory_writer_fence AFTER INSERT ON society.lineages FOR EACH ROW '
              'EXECUTE FUNCTION "source_directory_lifecycle".fence_lineages();')
    data = f"INSERT INTO payload VALUES ('kept'' text\n{legacy}\n');\n"
    function = f"CREATE FUNCTION other() RETURNS text AS $body$\n{legacy}\n$body$ LANGUAGE sql;\n"
    old_registry = ('CREATE TRIGGER directory_dependency_guard AFTER INSERT ON resource_registry.registry_documents '
                    'FOR EACH ROW EXECUTE FUNCTION "source_directory_lifecycle".guard_resource();')
    assert portable_restore_sql(old_registry) == ''
    unrelated = legacy.replace("society.lineages", "workspace.workspaces") + '\n'
    assert portable_restore_sql(data + function + unrelated + legacy + '\n') == data + function + unrelated + '\n'


def test_release_retry_preserves_prior_terminal_task():
    from management_common.tasks.store import read_task
    from management_portal.distribution import tasks
    from management_portal.distribution.store import database
    store = ReleaseStore()
    run = store.create_run(actor="viewer", request_key="retry", mode="publish", snapshot={})
    identifier = run["run_id"]
    failed = store.report(identifier,state="failed",stage="generation",expected_revision=1,
                          evidence={"error":"archive failed"})
    new = store.report(identifier,state="generating",stage="code_repair",
                       expected_revision=failed["revision"],evidence={"attempt":2})
    with database().read() as c:
        previous = read_task(c,tasks.KIND,identifier)
        assert previous["state"] == "failed" and previous["last_error"] == "archive failed"
        assert new["task_id"] != previous["task_id"]
        assert read_task(c,tasks.KIND,new["task_id"])["progress"]["step"] == "generating"


def test_recover_dispatch_until_family_accepts(monkeypatch):
    from management_portal.distribution import service, tasks
    run = ReleaseStore().create_run(actor="viewer",request_key="dispatch",mode="publish",snapshot={})
    calls = []
    def dispatch(record):
        calls.append(record["run_id"])
        if len(calls) == 1:
            raise RuntimeError("No acknowledgement")
    monkeypatch.setattr(service,"dispatch_run",dispatch)
    facts = {"run_id":run["run_id"]}
    with pytest.raises(RuntimeError,match="No acknowledgement"):
        tasks.advance(run["run_id"],facts)
    assert tasks.advance(run["run_id"],facts) == 60
    assert tasks.advance(run["run_id"],facts) == 60
    assert calls == [run["run_id"],run["run_id"]]
