"""
:module: platform.core
"""
from tests.support.tau_fixture_cleanup_test_support import allocate
import json
from types import SimpleNamespace

import pytest
from management_portal.features.wall import backend as wall
from management_portal.features.test_framework import tau_fixtures
from management_portal.features.test_framework.runner_adapters import TauAdapter
from tests.support.wall_test_support import wall_project  # noqa: F401




def test_workspace_cleanup_uses_unconditional_domain_deletion(monkeypatch):
    """引用与绑定不再阻止注销；目录删除由对象 owner 的队列负责。"""
    from management_portal.hatg import isa_client
    wid = 'workspace_bbbbbbbbbbbb'
    calls = []
    def call(actor, name, args, **kw):
        calls.append((name, args, kw['key']))
        assert actor == 'test-actor'
    monkeypatch.setattr(isa_client, 'call', call)
    tau_fixtures._release_resource(wid, 'cleanup')
    assert [c[0] for c in calls] == ['UnregisterResource']


def test_content_fixture_is_in_area_and_cleanup_reaches_wall_owner(tmp_path, monkeypatch):
    """WALL 夹具落在 features 区域，先注销产品再删文件，证据仍在 runtime"""
    from management_common.instance.locations import current_instance
    from management_portal.features.test_framework import tau_fixture_paths
    root = tmp_path / 'run'; root.mkdir()
    content = tau_fixture_paths.prepare_content(root)
    assert content.is_relative_to(current_instance().area('features'))
    assert current_instance().reference(content).startswith('features:')
    assert tau_fixture_paths.prepare_content(root) == content
    repo = content / 'wall-test-repo'; repo.mkdir()
    (root / 'evidence.png').write_bytes(b'png')
    calls = []
    def release(path, manifest, actor, **kwargs):
        assert repo.is_dir()
        calls.append(path)
        return {'projects': ['sample'] if path == content else [], 'items': 0}, []
    monkeypatch.setattr(tau_fixtures, 'contributions', lambda name: [('wall', release)] if name == 'test.fixtures' else [])
    result = tau_fixtures.cleanup(root)
    assert calls == [root.resolve(), content]
    assert result['projects'] == ['sample']
    assert not content.exists() and (root / 'evidence.png').exists()


def test_content_fixture_replacement_is_refused_before_product_cleanup(tmp_path, monkeypatch):
    """夹具根被替换时不得注销或删除替代目录"""
    from management_portal.features.test_framework import tau_fixture_paths
    from management_portal.features import registry as portal_features
    root = tmp_path / 'run'; root.mkdir()
    content = tau_fixture_paths.prepare_content(root)
    content.rmdir()
    content.symlink_to(tmp_path, target_is_directory=True)
    monkeypatch.setattr(portal_features, 'contributions', lambda name: pytest.fail('cleanup reached product'))
    with pytest.raises(ValueError, match='escape'):
        tau_fixtures.cleanup(root)
    content.unlink()


@pytest.mark.parametrize('directory_missing', [False, True])
@pytest.mark.parametrize('allocated', [False, True])
def test_workspace_cleanup_requires_allocation_not_only_directory(tmp_path, monkeypatch, directory_missing, allocated):
    """位置不能证明归属；只有本轮分配对象可注销，未知登记阻止删除目录。"""
    from management_common.resource.identity import get_resource_type_registry
    from management_portal.resources.workspace.store import get_workspace_store, now
    from management_portal.features.test_framework import tau_fixture_paths
    from management_portal.features import registry as portal_features
    root = tmp_path / 'case'; root.mkdir()
    content = tau_fixture_paths.prepare_content(root)
    repo = content / 'repo'; repo.mkdir()
    outside = tmp_path / 'outside'; outside.mkdir()
    store = get_workspace_store()
    new_id = lambda: get_resource_type_registry().new_id('workspace')
    wid = store.for_path(str(repo), new_id=new_id)
    keep = store.for_path(str(outside), new_id=new_id)
    if allocated:
        allocate(root, wid)
    if directory_missing:
        repo.rmdir()
        content.rmdir()
    calls = []
    monkeypatch.setattr(portal_features, 'contributions', lambda name: [])
    def release(rid, key):
        assert rid == wid and repo.is_dir() is (not directory_missing)
        calls.append(rid)
        store.database.write(lambda conn: store.mark_deleted(rid, deleted_at=now(), deleted_by='test-actor', connection=conn))
    monkeypatch.setattr(tau_fixtures, '_release_resource', release)
    if not allocated:
        with pytest.raises(RuntimeError, match='不能凭路径'):
            tau_fixtures.cleanup(root)
        assert calls == [] and store.rows([wid]) and store.rows([keep])
        assert content.exists() is (not directory_missing)
        return
    result = tau_fixtures.cleanup(root)
    assert calls == [wid] and wid in result['resources']
    assert not store.rows([wid]) and store.rows([keep]) and outside.is_dir()
    assert not content.exists()


@pytest.mark.parametrize('resources', [
    [{'resource_id': 'resident_123456789abc', 'deleted': True}],
    'resident_123456789abc', ['bad/path'], [None],
])
def test_invalid_resource_manifest_keeps_files_without_business_mutations(tmp_path, monkeypatch, resources):
    """资源清单格式非法时清理报错，保留文件且不做业务删除"""
    manifest = {'resources': resources}
    (tmp_path / 'test-fixtures.json').write_text(json.dumps(manifest))
    sample = tmp_path / 'fixtures'
    sample.mkdir()
    (sample / 'data.txt').write_text('retain for cleanup')
    monkeypatch.setattr(wall, 'projects', lambda actor: pytest.fail('Invalid manifest reached business cleanup'))
    with pytest.raises(ValueError, match='资源或 Project ID 字符串数组'):
        tau_fixtures.cleanup(tmp_path)
    assert (sample / 'data.txt').exists()
    assert json.loads((tmp_path / 'test-fixtures.json').read_text()) == manifest


def test_cleanup_unregisters_only_case_projects_before_deleting_files(tmp_path, monkeypatch):
    """清理先注销用例目录内的 Project 再删文件，不动目录外项目和截图

    :module: operations.test-framework
    :design: decision_c953eab654cd
    """
    root = tmp_path / 'case'
    sample = root / 'fixtures' / 'repo'
    sample.mkdir(parents=True)
    (sample / 'SPEC.md').write_text('# Sample')
    (root / 'helpers').mkdir()
    (root / 'helpers' / 'run.js').write_text('sample')
    (root / 'evidence.png').write_bytes(b'png')
    outside = tmp_path / 'outside'; outside.mkdir()
    (root / 'fixtures' / 'link').symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(wall, 'projects', lambda actor: {'projects': [
        {'id': 'sample', 'root': str(sample)},
        {'id': 'other', 'root': str(outside)}]})
    monkeypatch.setattr(wall, '_read_state', lambda: {'jobs': {}})
    allocate(root, 'sample')
    calls = []
    def unregister(payload, actor):
        assert (sample / 'SPEC.md').exists()
        calls.append(payload['project'])
    monkeypatch.setattr(wall, 'unregister', unregister)
    tau_fixtures.cleanup(root)
    assert calls == ['sample']
    assert not sample.exists() and not (root / 'helpers').exists()
    assert outside.exists() and (root / 'evidence.png').exists()


def test_failed_business_cleanup_keeps_fixture_and_can_retry(tmp_path, monkeypatch):
    """注销 Project 失败时保留夹具文件，之后可以重试清理

    :module: operations.test-framework
    :design: decision_c953eab654cd
    """
    sample = tmp_path / 'fixtures' / 'repo'; sample.mkdir(parents=True)
    (sample / 'SPEC.md').write_text('# sample')
    monkeypatch.setattr(wall, 'projects', lambda actor: {'projects': [{'id': 'sample', 'root': str(sample)}]})
    allocate(tmp_path, 'sample')
    monkeypatch.setattr(wall, '_read_state', lambda: {'jobs': {}})
    monkeypatch.setattr(wall, 'unregister', lambda *a: (_ for _ in ()).throw(RuntimeError('Resident running')))
    with pytest.raises(RuntimeError, match='Resident running'):
        tau_fixtures.cleanup(tmp_path)
    assert (sample / 'SPEC.md').exists()
    monkeypatch.setattr(wall, 'unregister', lambda *a: None)
    tau_fixtures.cleanup(tmp_path)
    assert not sample.exists()


def test_cleanup_failure_receipt_is_not_complete(tmp_path, monkeypatch):
    """TAU 夹具清理失败时，清理回执标记为未完成并记录错误

    :module: operations.test-framework
    :design: decision_c953eab654cd
    """
    from management_portal.features.test_framework import runner_adapters
    monkeypatch.setattr(runner_adapters, '_terminate_artifact_helpers', lambda p: [])
    monkeypatch.setattr(runner_adapters, '_artifact_helper_targets', lambda p: [])
    monkeypatch.setattr(tau_fixtures, 'cleanup', lambda p: (_ for _ in ()).throw(RuntimeError('fixture remains')))
    with pytest.raises(RuntimeError, match='fixture remains'):
        object.__new__(TauAdapter).cleanup(run_dir=tmp_path, emit=lambda text: None)
    from management_portal.features.test_framework.storage import case_state
    receipt = case_state(tmp_path)['cleanup']
    assert receipt['complete'] is False and receipt['error'] == 'fixture remains'


@pytest.mark.parametrize('outcome', ['deleted', 'missing', 'failed'])
def test_upload_handles_use_file_cleanup_and_preserve_failed_cleanup(tmp_path, monkeypatch, outcome):
    """上传文件直接经内部文件清理，I/O失败时保留清单和夹具。"""
    from management_portal.resources import upload_files

    upload_id = 'upload_' + 'a' * 24
    allocate(tmp_path, upload_id)
    manifest = tmp_path / 'test-fixtures.json'
    manifest.write_text(json.dumps({'resources': [], 'uploads': [upload_id]}))
    sample = tmp_path / 'fixtures'; sample.mkdir()
    monkeypatch.setattr(wall, 'projects', lambda actor: {'projects': []})
    def remove(actual_id):
        assert actual_id == upload_id
        if outcome == 'failed':
            raise OSError('file cleanup failed')
        return {'upload_id': upload_id, 'deleted': outcome == 'deleted'}
    monkeypatch.setattr(upload_files, 'remove_upload', remove)
    if outcome == 'failed':
        with pytest.raises(RuntimeError, match='file cleanup failed'):
            tau_fixtures.cleanup(tmp_path)
        assert sample.exists()
        assert json.loads(manifest.read_text())['uploads'] == [upload_id]
    else:
        assert tau_fixtures.cleanup(tmp_path)['uploads'] == [upload_id]
        assert json.loads(manifest.read_text())['uploads'] == []
        assert not sample.exists()


def test_run_cleanup_removes_allocated_upload_without_instruction(monkeypatch):
    from datetime import datetime, timezone
    from management_common.portal.paths import path
    from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope
    from management_common.upload.retention import created
    from management_portal.hatg import isa_client
    from management_portal.features.test_framework.run_cleanup import finish_run

    upload_id = 'upload_' + 'b' * 24
    directory = path('uploads') / upload_id
    store = LifecycleStore()
    scope = store.open('upload-test', actor='test-actor', run_id='upload-run', case_id='cleanup')
    with lifecycle_scope(scope, actor='test-actor'):
        created(directory, upload_id=upload_id,
                created_at=datetime.now(timezone.utc).isoformat())
        (directory / 'meta.json').write_text(json.dumps({'upload_id': upload_id, 'ready': True,
            'file_name': 'sample.txt'}))
        (directory / 'sample.txt').write_text('fixture')
    def unexpected_instruction(*args, **kwargs):
        pytest.fail('Upload file cleanup must not call HATG')
    monkeypatch.setattr(isa_client, 'call', unexpected_instruction)
    result = finish_run('upload-run')
    assert result['status'] == 'complete', result
    assert result['resources'] == [upload_id]
    assert not directory.exists() and not store.pending(scope)
    assert store.scope(scope)['state'] == 'complete'


def test_legacy_scripts_removed_even_when_report_is_missing(tmp_path):
    """没有夹具清单时仍删除遗留脚本，保留截图

    :module: operations.test-framework
    :design: decision_c953eab654cd
    """
    (tmp_path / 'helper.py').write_text('pass')
    (tmp_path / 'screenshot.png').write_bytes(b'png')
    tau_fixtures.cleanup(tmp_path)
    assert not (tmp_path / 'helper.py').exists() and (tmp_path / 'screenshot.png').exists()


@pytest.mark.parametrize('kind', ['resident', 'lineage'])
def test_collaboration_fixtures_use_their_owner_and_verify_deletion(tmp_path, monkeypatch, kind):
    """测试样本通过 Resident 与 Lineage 生命周期回收

    清理精确样本身份，调用所属删除入口并确认删除完成，不向资源登记表请求替代删除。

    :module: operations.test-workbench
    """
    from management_portal.hatg import isa_client; from management_portal.society_service.resident import handoff as resident_handoff
    from management_portal.resources.providers import collaboration
    from management_portal.resources import deleted_identity_boundary
    def deleted_keys(keys):
        assert keys == [(kind, resource_id)]
        calls.append("deleted_identity")
        return set(keys) if deleted else set()
    monkeypatch.setattr(deleted_identity_boundary, "deleted_resource_keys", deleted_keys)
    providers = {}
    collaboration.install_mutation_provider(SimpleNamespace(register_mutation_provider=lambda types, **kwargs: providers.update(kwargs)))
    resource_id = f'{kind}_123456789abc'
    allocate(tmp_path, resource_id)
    lineage_id = 'lineage_123456789abc'
    path = tmp_path / 'test-fixtures.json'
    path.write_text(json.dumps({'resources': [resource_id]}))
    monkeypatch.setattr(wall, 'projects', lambda actor: {'projects': []})
    calls = []
    deleted = False
    def release(**kwargs):
        nonlocal deleted
        assert kwargs == {'actor': 'test-actor', 'resident_id': resource_id, 'lineage_id': lineage_id}
        calls.append('release_resident')
        deleted = True
    def instruction(actor, name, arguments, **kwargs):
        nonlocal deleted
        if name == 'UnregisterResource':
            assert arguments == {'resource_id': resource_id}
            return providers['unregister'](resource_id, actor=actor)
        assert actor == 'test-actor' and arguments == {f'{kind}_id': resource_id}
        calls.append(name)
        if name == 'DeleteLineage':
            deleted = True
            return {}
        assert name == ('GetResident' if kind == 'resident' else 'GetLineage')
        if deleted:
            from management_portal.hatg.contracts import InstructionError
            raise InstructionError('instruction.not_found', resource_id)
        return {kind: {'lineage_id': lineage_id}}
    monkeypatch.setattr(isa_client, 'call', instruction)
    monkeypatch.setattr(resident_handoff, 'release_resident', release)
    tau_fixtures.cleanup(tmp_path)
    assert calls == (['GetResident', 'deleted_identity', 'release_resident', 'deleted_identity'] if kind == 'resident'
                     else ['GetLineage', 'deleted_identity', 'DeleteLineage', 'deleted_identity'])
    assert json.loads(path.read_text())['resources'] == []

    # A masked denial on a later cleanup cannot confirm the object's deletion.
    from management_portal.hatg.contracts import InstructionError
    def hidden(*args, **kwargs):
        raise InstructionError('instruction.not_found', 'hidden', details={'reason': 'no_permit'})
    monkeypatch.setattr(isa_client, 'call', hidden)
    with pytest.raises(InstructionError) as denied:
        providers['unregister'](resource_id, actor='test-actor')
    assert denied.value.details == {'reason': 'no_permit'}


@pytest.mark.parametrize('code', ['instruction.not_found', 'instruction.forbidden'])
def test_missing_fixture_is_complete_but_denied_fixture_is_preserved(tmp_path, monkeypatch, code):
    """已删除测试样本可重复清理，拒绝访问保留待办

    仅正式不存在回执完成清理；权限错误保留样本清单供检查与重试。

    :module: operations.test-workbench
    """
    from management_portal.hatg import isa_client
    from management_portal.hatg.contracts import InstructionError
    path = tmp_path / 'test-fixtures.json'
    manifest = {'resources': ['resident_123456789abc']}
    allocate(tmp_path, manifest['resources'][0])
    path.write_text(json.dumps(manifest))
    monkeypatch.setattr(wall, 'projects', lambda actor: {'projects': []})
    def instruction(*args, **kwargs):
        raise InstructionError(code, 'fixture unavailable')
    monkeypatch.setattr(isa_client, 'call', instruction)
    if code == 'instruction.not_found':
        tau_fixtures.cleanup(tmp_path)
        assert json.loads(path.read_text())['resources'] == []
    else:
        with pytest.raises(RuntimeError, match='fixture unavailable'):
            tau_fixtures.cleanup(tmp_path)
        assert json.loads(path.read_text())['resources'] == manifest['resources']


@pytest.mark.parametrize('resolution', ['instruction.not_found', 'instruction.forbidden',
                                        'instruction.owner_unavailable', 'hidden', 'existing'])
def test_deleted_fixture_permission_facts_do_not_prevent_confirming_absence(monkeypatch, resolution):
    """注销删除权限事实后，框架用同一主体的正式解析确认缺失。

    :module: operations.test-workbench
    :design: decision_c953eab654cd
    """
    from management_portal.hatg import isa_client
    from management_portal.hatg.contracts import InstructionError
    rid = 'information_123456789abc'
    calls = []
    def instruction(actor, name, arguments, **kwargs):
        assert actor == 'test-actor'
        calls.append(name)
        if name == 'UnregisterResource':
            assert arguments == {'resource_id': rid}
            raise InstructionError('instruction.forbidden', 'permission facts removed or denied')
        assert name == 'ResolveResource' and arguments == {'address': rid}
        if resolution == 'hidden':
            raise InstructionError('instruction.not_found', 'hidden', details={'reason': 'no_permit'})
        if resolution != 'existing':
            raise InstructionError(resolution, 'resolution result')
        return {'resource': {'resource_id': rid}}
    monkeypatch.setattr(isa_client, 'call', instruction)
    if resolution == 'instruction.not_found':
        tau_fixtures._release_resource(rid, 'cleanup')
    else:
        with pytest.raises(InstructionError):
            tau_fixtures._release_resource(rid, 'cleanup')
    assert calls == ['UnregisterResource', 'ResolveResource']


@pytest.mark.parametrize('outcome', ['complete', 'pending', 'hidden', 'wrong_identity'])
def test_project_cleanup_requires_original_deleter_owner_receipt(monkeypatch, outcome):
    """Removed permission facts require authoritative completion, never a denied read.

    :module: operations.test-workbench
    :design: decision_c953eab654cd
    """
    from management_portal.hatg import isa_client
    from management_portal.hatg.contracts import InstructionError
    calls = []
    def instruction(actor, name, arguments, **kwargs):
        assert actor == 'test-actor' and arguments == {'project_id': 'sample'}
        calls.append(name)
        if name == 'DeleteProject':
            raise InstructionError('instruction.forbidden', 'no remaining permission facts')
        assert name == 'GetProjectDeletion'
        if outcome == 'hidden':
            raise InstructionError('instruction.not_found', 'not available')
        return {'project_id': 'other' if outcome == 'wrong_identity' else 'sample',
                'registration_status': 'unregistered',
                'effects': {'status': 'pending' if outcome == 'pending' else 'complete'}}
    monkeypatch.setattr(isa_client, 'call', instruction)
    if outcome == 'complete':
        tau_fixtures._release_resource('sample', 'cleanup')
    else:
        with pytest.raises((InstructionError, RuntimeError)):
            tau_fixtures._release_resource('sample', 'cleanup')
    assert calls == ['DeleteProject', 'GetProjectDeletion']


@pytest.mark.parametrize('outcome', ['deleted', 'missing', 'raced', 'busy', 'denied', 'incomplete'])
def test_paper_fixture_cleanup_uses_product_deletion_and_preserves_failures(tmp_path, monkeypatch, outcome):
    """Paper 测试样本经产品生命周期清理并核验删除

    验证正常删除、不存在和并发删除可幂等完成；忙碌、权限拒绝或删除未完成时保留精确资源清单与样例文件，避免通用注销绕过 Paper 绑定和评审的回收。

    :importance: P1
    :design: decision_c953eab654cd
    """
    from management_portal.hatg import isa_client; from management_portal.features.paper import resources as paper_resources, store as paper_store
    from management_portal.features.paper import resource_provider as paper_provider
    providers = {}
    paper_provider.install_mutation_provider(SimpleNamespace(register_mutation_provider=lambda kind, **kwargs: providers.update(kwargs)))

    paper_id = 'paper_123456789abc'
    allocate(tmp_path, paper_id)
    manifest = tmp_path / 'test-fixtures.json'
    manifest.write_text(json.dumps({'resources': [paper_id]}))
    sample = tmp_path / 'fixtures'; sample.mkdir()
    monkeypatch.setattr(wall, 'projects', lambda actor: {'projects': []})
    def unregister(actor, name, arguments, **kwargs):
        assert name == 'UnregisterResource' and arguments == {'resource_id': paper_id}
        return providers['unregister'](paper_id, actor=actor)
    monkeypatch.setattr(isa_client, 'call', unregister)
    exists = outcome != 'missing'
    calls = []
    monkeypatch.setattr(paper_store, '_paper_by_id', lambda rid: {'id': rid} if exists else None)
    def delete(payload, actor):
        nonlocal exists
        assert payload == {'paper_id': paper_id} and actor == 'test-actor'
        calls.append(paper_id)
        if outcome == 'busy': raise RuntimeError('review busy')
        if outcome == 'denied': raise PermissionError('permission denied')
        if outcome != 'incomplete': exists = False
        if outcome == 'raced': raise KeyError('paper not found')
        return {'deleted': True}
    monkeypatch.setattr(paper_resources, 'delete_paper', delete)
    if outcome in {'busy', 'denied', 'incomplete'}:
        with pytest.raises(RuntimeError, match='review busy|permission denied|删除尚未完成'):
            tau_fixtures.cleanup(tmp_path)
        assert sample.exists()
        assert json.loads(manifest.read_text())['resources'] == [paper_id]
    else:
        tau_fixtures.cleanup(tmp_path)
        assert not sample.exists()
        assert json.loads(manifest.read_text())['resources'] == []
    assert calls == ([] if outcome == 'missing' else [paper_id])


@pytest.mark.parametrize('outcome', ['deleted', 'missing', 'raced', 'busy', 'denied', 'incomplete', 'generating'])
def test_review_cleanup_uses_paper_owner_and_retains_failed_allocations(tmp_path, monkeypatch, outcome):
    """评审资源经论文后端删除，删除失败、未完成或仍在生成时留在清单中"""
    from management_portal.hatg import isa_client; from management_portal.features.paper import reviews as paper_reviews, state_store as paper_state_store
    from management_portal.resources.providers import install_mutation_providers
    providers = {}
    install_mutation_providers.for_type(SimpleNamespace(
        register_mutation_provider=lambda kind, **handlers: providers.update({kind: handlers})
    ), 'review')
    review_id = 'review_123456789abc'
    allocate(tmp_path, review_id)
    manifest = tmp_path / 'test-fixtures.json'
    manifest.write_text(json.dumps({'resources': [review_id]}))
    monkeypatch.setattr(wall, 'projects', lambda actor: {'projects': []})
    exists = outcome != 'missing'
    monkeypatch.setattr(paper_state_store, 'get', lambda kind, rid: {'review_id': rid} if exists else None)
    monkeypatch.setattr(paper_state_store, 'records', lambda kind: [
        {'review_id': review_id, 'status': 'running'}] if outcome == 'generating' else [])
    calls = []

    def delete(payload, actor):
        nonlocal exists
        assert payload == {'review_id': review_id} and actor == 'test-actor'
        calls.append(review_id)
        if outcome == 'busy': raise RuntimeError('review busy')
        if outcome == 'denied': raise PermissionError('permission denied')
        if outcome != 'incomplete': exists = False
        if outcome == 'raced': raise KeyError('review not found')

    monkeypatch.setattr(paper_reviews, 'delete_review', delete)
    monkeypatch.setattr(isa_client, 'call', lambda actor, name, arguments, **kwargs:
                        providers['review']['unregister'](arguments['resource_id'], actor=actor))
    if outcome in {'busy', 'denied', 'incomplete', 'generating'}:
        with pytest.raises(RuntimeError, match='review busy|permission denied|删除尚未完成|评审生成尚未结束'):
            tau_fixtures.cleanup(tmp_path)
        assert json.loads(manifest.read_text())['resources'] == [review_id]
    else:
        tau_fixtures.cleanup(tmp_path)
        assert json.loads(manifest.read_text())['resources'] == []
    assert calls == ([] if outcome in {'missing', 'generating'} else [review_id])


def test_repaired_cleanup_owner_is_not_blocked_by_a_cached_failed_instruction(tmp_path, monkeypatch):
    """资源注销方修复后重试清理换用新幂等键，不被缓存的失败结果阻挡"""
    from management_portal.hatg import isa_client
    from management_portal.hatg.contracts import InstructionError
    resource_id = 'review_123456789abc'
    allocate(tmp_path, resource_id)
    manifest = tmp_path / 'test-fixtures.json'
    manifest.write_text(json.dumps({'resources': [resource_id]}))
    monkeypatch.setattr(wall, 'projects', lambda actor: {'projects': []})
    failed_keys = set()
    calls = []
    repaired = False

    def unregister(actor, name, arguments, *, key):
        calls.append(key)
        if not repaired or key in failed_keys:
            failed_keys.add(key)
            raise InstructionError('instruction.failed', 'owner not installed')
        return {'resource_id': resource_id}

    monkeypatch.setattr(isa_client, 'call', unregister)
    with pytest.raises(RuntimeError, match='owner not installed'):
        tau_fixtures.cleanup(tmp_path)
    assert json.loads(manifest.read_text())['resources'] == [resource_id]
    repaired = True
    assert tau_fixtures.cleanup(tmp_path)['resources'] == [resource_id]
    assert len(set(calls)) == 2


def test_unallocated_manifest_does_not_turn_missing_or_existing_id_into_owned_fixture(tmp_path, monkeypatch):
    from management_portal.hatg import isa_client
    sample = tmp_path / 'fixtures'; sample.mkdir()
    (tmp_path / 'test-fixtures.json').write_text(json.dumps({'resources': ['resident_0123456789ab']}))
    monkeypatch.setattr(isa_client, 'call', lambda *a, **kw: pytest.fail('unowned deletion attempted'))
    with pytest.raises(ValueError, match='分配记录'):
        tau_fixtures.cleanup(tmp_path)
    assert sample.exists()


def test_ambiguous_cleanup_resumes_original_instruction_after_restart(tmp_path, monkeypatch):
    from management_portal.hatg import isa_client
    rid = 'review_abcdefabcdef'
    allocate(tmp_path, rid)
    calls = []
    def release(actor, name, args, *, key=None):
        if name == 'GetInstructionExecution':
            assert args['idempotency_key'] == calls[0]
            return {'status': 'committed'}
        calls.append(key)
        if len(calls) == 1:
            raise ConnectionError('committed reply unknown')
        return {'resource_id': rid}
    monkeypatch.setattr(isa_client, 'call', release)
    with pytest.raises(RuntimeError, match='reply unknown'):
        tau_fixtures.cleanup(tmp_path)
    assert tau_fixtures.cleanup(tmp_path)['resources'] == [rid]
    assert len(calls) == 2 and calls[0] == calls[1]


def test_wall_project_path_does_not_replace_creation_provenance(tmp_path, monkeypatch):
    sample = tmp_path / 'fixtures' / 'repo'; sample.mkdir(parents=True)
    monkeypatch.setattr(wall, 'projects', lambda actor: {'projects': [{'id': 'foreign', 'root': str(sample)}]})
    monkeypatch.setattr(wall, 'unregister', lambda *a: pytest.fail('unowned WALL project removed'))
    with pytest.raises(RuntimeError, match='不能仅凭目录'):
        tau_fixtures.cleanup(tmp_path)
    assert sample.is_dir()


def test_wall_registration_records_case_scope_and_retries_do_not_adopt_existing(wall_project, tmp_path):
    from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope
    root = tmp_path / 'owned-wall'; root.mkdir()
    (root / 'SPEC.md').write_text('# Isolated project')
    store = LifecycleStore()
    first = store.open('wall-first', actor='owner', run_id='first', case_id='fixture')
    second = store.open('wall-second', actor='owner', run_id='second', case_id='fixture')
    with lifecycle_scope(first, actor='owner'):
        record = wall.register({'root': str(root), 'project_id': 'AI员工'}, 'owner')['project']
    assert store.owns(first, record['id'])
    with lifecycle_scope(second, actor='owner'):
        again = wall.register({'root': str(root), 'project_id': 'AI员工'}, 'owner')['project']
    assert again['id'] == record['id'] and not store.owns(second, record['id'])


def test_fixture_owner_stops_background_before_sealing(tmp_path, monkeypatch):
    from management_common.resource.lifecycle import LifecycleStore
    sample = tmp_path / 'fixtures'; sample.mkdir()
    phases = []
    monkeypatch.setattr(LifecycleStore, 'seal', lambda *a, **kw: phases.append('seal'))
    def stop(*args, **kw):
        phases.append('stop'); return {}, []
    monkeypatch.setattr(tau_fixtures, 'contributions', lambda name: [('wall', stop)] if name == 'test.fixtures' else [])
    tau_fixtures.cleanup(tmp_path)
    assert phases == ['stop', 'seal']


def test_run_fallback_stops_only_recorded_wall_work_before_unregistration(tmp_path, monkeypatch, wall_project):
    from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope
    from management_portal.features.test_framework import tau_fixture_paths
    from management_portal.features.test_framework.run_cleanup import finish_run
    from management_portal.features.wall import residents

    actor = 'owner'
    run_id = 'fixture-test'
    case = tmp_path / 'case'
    scope_store = LifecycleStore()
    scope = scope_store.open(str(case), actor=actor, run_id=run_id, case_id='case')
    monkeypatch.setattr(tau_fixtures, 'TAU_ACTOR', actor)
    fixture_root = tau_fixture_paths.prepare_content(case)
    (fixture_root / 'SPEC.md').write_text('# Owned fixture')
    with lifecycle_scope(scope, actor=actor):
        rid = wall.register({'root': str(fixture_root), 'project_id': 'AI员工'}, actor)['project']['id']
    other_root = tmp_path / 'other'
    other_root.mkdir()
    (other_root / 'SPEC.md').write_text('# Unrelated local project')
    other = wall.register({'root': str(other_root), 'project_id': 'AI员工'}, actor)['project']['id']

    job = {'project': rid, 'actor': actor, 'id': 'fixture-job', 'status': 'running'}
    unrelated = {'project': other, 'actor': actor, 'id': 'unrelated-job', 'status': 'running'}
    phases = []
    read_state = wall._read_state
    monkeypatch.setattr(wall, '_read_state', lambda: {
        **read_state(), 'jobs': {job['id']: job, unrelated['id']: unrelated},
    })
    monkeypatch.setattr(residents, 'release', lambda *args, **kwargs: set())

    def stop(args, caller):
        assert args == {'project': rid, 'action': 'stop', 'job_id': job['id']}
        assert caller == actor
        phases.append('stop')
        job['status'] = 'cancelled'

    unregister = wall._unregister

    def unregister_scoped(args, caller):
        assert args == {'project': rid} and caller == actor
        assert job['status'] == 'cancelled'
        phases.append('unregister')
        return unregister(args, caller)

    monkeypatch.setattr(wall, 'action', stop)
    monkeypatch.setattr(wall, '_unregister', unregister_scoped)
    result = finish_run(run_id)
    assert result['status'] == 'complete', result
    assert phases == ['stop', 'unregister']
    assert result['resources'] == [rid]
    receipt, = result['wall_unregister_receipts']
    assert receipt['scope_id'] == scope and receipt['wall_id'] == rid and receipt['audit_id']
    assert wall.test_project_absent(rid, actor)
    assert wall.project(other, actor)['id'] == other and unrelated['status'] == 'running'
