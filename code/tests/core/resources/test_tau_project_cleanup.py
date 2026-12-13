"""TAU Project identity exceptions use the Project lifecycle owner.

:module: workflow.project
"""
from tests.support.directory_task_support import run_directory_tasks
import json

import pytest

from management_common.resource.lifecycle import LifecycleStore
from management_portal.hatg import isa_client
from management_portal.hatg.contracts import InstructionError
from management_portal.features.test_framework import tau_fixtures
from tests.support.tau_fixture_cleanup_test_support import allocate


@pytest.mark.parametrize('project_id', ['TAU-run-home', '验收项目', 'project-named', 'project_123456789abc'])
def test_named_project_uses_authoritative_deletion(monkeypatch, tmp_path, project_id):
    """自然名和看似前缀的 Project 均经唯一 owner 删除，重试不重复提交。

    :module: operations.test-framework
    :design: decision_c953eab654cd
    """
    calls = []
    def call(actor, name, arguments, **options):
        assert actor == 'test-actor'
        calls.append((name, arguments, options))
        assert name == 'DeleteProject' and arguments == {'project_id': project_id}
        return {'project_id': project_id, 'registration_status': 'unregistered',
                'effects': {'status': 'complete'}}
    monkeypatch.setattr(isa_client, 'call', call)
    tau_fixtures._release_resource(project_id, 'project-cleanup')
    tau_fixtures._release_resource(project_id, 'project-cleanup')
    assert [name for name, _, _ in calls] == ['DeleteProject']
    assert calls[-1][2]['key'].startswith('project-cleanup:')


@pytest.mark.parametrize('outcome', ['missing', 'denied', 'no_permit', 'unavailable', 'pending', 'wrong_identity'])
def test_project_cleanup_failure_is_not_absence(monkeypatch, outcome):
    """缺失可收口；拒绝、服务异常、身份错误和未完副作用保留待办。

    :module: operations.test-framework
    """
    from management_portal.features.wall import backend as wall_backend
    pid = 'TAU-project-cleanup'
    calls = []
    monkeypatch.setattr(wall_backend, 'projects', lambda actor: {'projects': []})
    def call(actor, name, arguments, **options):
        calls.append(name)
        assert actor == 'test-actor' and arguments == {'project_id': pid}
        if name == 'GetProjectDeletion':
            assert outcome == 'denied'
            raise InstructionError('instruction.forbidden', 'receipt denied')
        assert name == 'DeleteProject'
        codes = {'missing': 'instruction.not_found', 'denied': 'instruction.forbidden',
                 'no_permit': 'instruction.not_found', 'unavailable': 'instruction.owner_unavailable'}
        if outcome in codes:
            raise InstructionError(codes[outcome], outcome,
                                   details={'reason': 'no_permit'} if outcome == 'no_permit' else {})
        return {'project_id': 'other' if outcome == 'wrong_identity' else pid,
                'registration_status': 'unregistered', 'effects': {'status': 'pending'}}
    monkeypatch.setattr(isa_client, 'call', call)
    if outcome == 'missing':
        tau_fixtures._release_resource(pid, 'project-failure')
    else:
        with pytest.raises((InstructionError, RuntimeError, ValueError)):
            tau_fixtures._release_resource(pid, 'project-failure')
    assert 'UnregisterResource' not in calls
    assert calls == (['DeleteProject', 'GetProjectDeletion'] if outcome == 'denied' else ['DeleteProject'])


@pytest.mark.parametrize('receipt', ['denied', 'pending', 'wrong_identity', 'still_registered', 'complete'])
def test_denied_project_cleanup_requires_same_actor_completed_receipt(monkeypatch, receipt):
    """删除权限事实已消失时，仅同主体确认的完整 owner 回执可结算清理。"""
    pid = 'TAU-project-receipt-' + receipt
    calls = []

    def call(actor, name, arguments, **options):
        calls.append(name)
        assert actor == 'test-actor' and arguments == {'project_id': pid}
        if name == 'DeleteProject' or receipt == 'denied':
            raise InstructionError('instruction.forbidden', 'not allowed')
        assert name == 'GetProjectDeletion'
        return {'project_id': 'other' if receipt == 'wrong_identity' else pid,
                'registration_status': 'registered' if receipt == 'still_registered' else 'unregistered',
                'effects': {'status': 'pending' if receipt == 'pending' else 'complete'}}

    monkeypatch.setattr(isa_client, 'call', call)
    if receipt == 'complete':
        tau_fixtures._release_resource(pid, 'receipt-confirmation')
    else:
        with pytest.raises((InstructionError, RuntimeError)):
            tau_fixtures._release_resource(pid, 'receipt-confirmation')
    assert calls == ['DeleteProject', 'GetProjectDeletion']


@pytest.mark.parametrize('owner', ['absent', 'registered', 'pending', 'wall', 'open_scope'])
def test_closed_test_project_cleanup_checks_both_registries(tmp_path, monkeypatch, owner):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from management_portal.resources import project_registry; from management_portal.features.wall import backend as wall_backend
    from management_portal.resources import project_deletion_effects

    pid = 'project-446a38ff874400ce'
    scope = allocate(tmp_path, pid)
    if owner != 'open_scope':
        LifecycleStore().request_close(scope)
    monkeypatch.setattr(project_registry, 'projects_readonly', lambda: [{'id': pid}] if owner == 'registered' else [])
    monkeypatch.setattr(project_deletion_effects, '_job', lambda conn, project:
                        ({'cause': 'fixture'}, {'state': 'queued'}) if owner == 'pending' else (None, None))
    monkeypatch.setattr(project_deletion_effects, 'exclusive', lambda _id: nullcontext())
    monkeypatch.setattr(wall_backend, 'projects', lambda actor: {
        'capabilities': {'register': True},
        'projects': [{'id': pid}] if owner == 'wall' else [],
    })
    calls = []

    def call(actor, name, arguments, **options):
        assert actor == 'test-actor' and arguments == {'project_id': pid}
        calls.append(name)
        if name == 'DeleteProject':
            raise InstructionError('instruction.forbidden', 'not allowed')
        assert name == 'GetProjectDeletion'
        raise InstructionError('instruction.not_found', 'no own receipt')

    monkeypatch.setattr(isa_client, 'call', call)
    key = f'test-release:{scope}:{pid}'
    if owner == 'open_scope':
        with pytest.raises(ValueError, match='closing allocation'):
            tau_fixtures._release_resource(pid, key)
        assert not calls
        return
    if owner == 'absent':
        tau_fixtures._release_resource(pid, key)
        tau_fixtures._release_resource(pid, key)
    else:
        with pytest.raises(InstructionError, match='not allowed'):
            tau_fixtures._release_resource(pid, key)
    assert calls == ['DeleteProject', 'GetProjectDeletion']


def test_case_and_run_cleanup_share_project_owner(tmp_path, monkeypatch):
    """逐例及整轮清理处理已分配自然 Project，未分配对象保持不动。

    :module: operations.test-framework
    :design: decision_c953eab654cd
    """
    from management_portal.features import registry as portal_features; from management_portal.features.wall import backend as wall_backend
    from management_portal.features.test_framework.run_cleanup import finish_run
    projects = {'TAU-case-project', 'TAU-run-project', 'unrelated'}
    released = []
    def call(actor, name, arguments, **options):
        pid = arguments['project_id']
        assert pid != 'unrelated'
        assert name == 'DeleteProject'
        released.append(pid)
        projects.remove(pid)
        return {'project_id': pid, 'registration_status': 'unregistered', 'effects': {'status': 'complete'}}
    monkeypatch.setattr(isa_client, 'call', call)
    monkeypatch.setattr(portal_features, 'contributions', lambda name: [])
    monkeypatch.setattr(wall_backend, 'projects', lambda actor: {'projects': []})
    root = tmp_path / 'case'; root.mkdir()
    scope = allocate(root, 'TAU-case-project')
    (root / 'test-fixtures.json').write_text(json.dumps({'resources': ['TAU-case-project']}))
    tau_fixtures.cleanup(root)
    assert not LifecycleStore().pending(scope)
    other_scope = allocate(tmp_path / 'run', 'TAU-run-project')
    receipt = finish_run('fixture-test')
    assert receipt['status'] == 'complete'
    assert not LifecycleStore().pending(other_scope)
    assert released == ['TAU-case-project', 'TAU-run-project'] and projects == {'unrelated'}


def test_pending_project_effects_retry_same_deletion_receipt(monkeypatch):
    """项目身份已删但副作用未完时，不以读不到身份冒称清理完成。

    :module: operations.test-framework
    """
    keys = []
    def call(actor, name, arguments, **options):
        if name == 'GetInstructionExecution':
            assert arguments['idempotency_key'] == keys[0]
            return {'status': 'committed'}
        assert name == 'DeleteProject'
        keys.append(options['key'])
        return {'project_id': arguments['project_id'], 'registration_status': 'unregistered',
                'effects': {'status': 'pending'}}
    monkeypatch.setattr(isa_client, 'call', call)
    for _ in range(2):
        with pytest.raises(RuntimeError, match='unfinished owner effects'):
            tau_fixtures._release_resource('TAU-pending-effects', 'pending-effects')
    assert len(keys) == 2 and keys[0] == keys[1]


def test_named_project_cleanup_reaches_real_owner(tmp_path, monkeypatch):
    """隔离数据库中真实 Project 删除同时注销登记并交原生目录队列。

    :module: operations.test-framework
    :design: decision_c953eab654cd
    """
    from tests.support.project_deletion_test_support import _configure_project
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    from management_portal.resources import project_registry
    from management_portal.resources.project_deletion_effects import registration_release_complete
    project_root, _, _, _ = _configure_project(monkeypatch, tmp_path)
    assert not registration_release_complete('Example')
    from tests.support.project_deletion_test_support import finish_project_cleanup
    scope = allocate(tmp_path, 'Example')
    LifecycleStore().request_close(scope)
    key = f'test-release:{scope}:Example'
    with pytest.raises(RuntimeError, match='unfinished owner effects'):
        tau_fixtures._release_resource('Example', key)
    finish_project_cleanup('Example', monkeypatch)
    tau_fixtures._release_resource('Example', key)
    assert registration_release_complete('Example')
    assert project_registry.project('Example') is None
    run_directory_tasks(get_directory_cleanup_store())
    assert not project_root.exists()


def test_unallocated_natural_project_is_not_deletion_authority(tmp_path, monkeypatch):
    """手写自然项目名不授予清理权，文件和清单保留。

    :module: operations.test-framework
    """
    sample = tmp_path / 'fixtures'; sample.mkdir()
    manifest = tmp_path / 'test-fixtures.json'
    manifest.write_text(json.dumps({'resources': ['TAU-unowned']}))
    monkeypatch.setattr(isa_client, 'call', lambda *a, **kw: pytest.fail('unowned mutation'))
    with pytest.raises(ValueError, match='缺少本轮分配记录'):
        tau_fixtures.cleanup(tmp_path)
    assert sample.exists() and json.loads(manifest.read_text())['resources'] == ['TAU-unowned']


def test_workspace_migration_guard_does_not_erase_fixture(tmp_path, monkeypatch):
    """登记清单不可用时保留目录，不能以权限过滤发现替代完整阻挡检查。

    :module: operations.test-framework
    """
    from management_portal.features import registry as portal_features
    from management_portal.resources.workspace import store as workspace_store
    sample = tmp_path / 'fixtures'; sample.mkdir()
    (sample / 'keep.txt').write_text('retained')
    monkeypatch.setattr(portal_features, 'contributions', lambda name: [])
    def unavailable():
        raise RuntimeError('Workspace directory protocol migration requires the offline maintenance window')
    monkeypatch.setattr(workspace_store, 'get_workspace_store', unavailable)
    with pytest.raises(RuntimeError, match='offline maintenance window'):
        tau_fixtures.cleanup(tmp_path)
    assert (sample / 'keep.txt').read_text() == 'retained'


def test_hidden_workspace_registration_still_blocks_fixture_removal(tmp_path, monkeypatch):
    """同主体发现看不到登记时，完整登记阻挡仍保留目录和证据。

    实际权限引擎过滤发现结果；实际 Workspace 登记独立于发现可见性。
    实际显式拒绝读取后，不能把空列表当作全局无登记。

    :module: operations.test-framework
    :design: decision_c953eab654cd
    """
    from types import SimpleNamespace
    from tests.support.permission_test_support import enable, Fact
    from management_portal.features import registry as portal_features; from management_portal import resources
    from management_portal.resources import ResourceService
    from management_portal.resources.contracts import ResourceQuery
    from management_portal.resources.query import query_records
    from management_portal.resources.collaboration_registry import descriptor_resource_record
    from management_portal.resources.workspace.store import get_workspace_store

    sample = tmp_path / 'fixtures' / 'private-workspace'; sample.mkdir(parents=True)
    (sample / 'keep.txt').write_text('private registered business content')
    evidence = tmp_path / 'evidence.txt'; evidence.write_text('keep evidence')
    wid = 'workspace_123456789abc'
    store = get_workspace_store()
    store.ensure(wid, str(sample), title='Hidden registration')
    permissions = enable(monkeypatch)
    permissions.users('test-actor', 'workspace-owner')
    permissions.place(Fact('workspace', wid, creator='workspace-owner'))
    observer = 'test-actor'
    permissions.deny(observer, wid)
    assert not permissions.holds(observer, '@viewer', wid)
    record = descriptor_resource_record(store.descriptors([wid])[wid])
    # The inventory is indexed in both requests; only its actual ACL differs.
    index = SimpleNamespace(query=lambda **kwargs: query_records([record], ResourceQuery.from_kwargs(kwargs)))
    service = ResourceService(index_provider=index)
    assert service.query(actor='workspace-owner', resource_types=['workspace'])['total'] == 1
    hidden = service.query(actor=observer, resource_types=['workspace'])
    assert hidden['resources'] == [] and hidden['total'] == 0
    monkeypatch.setattr(resources, 'get_resource_service', lambda: service)
    monkeypatch.setattr(portal_features, 'contributions', lambda name: [])
    monkeypatch.setattr(isa_client, 'call', lambda *a, **kw: pytest.fail('hidden object must not be mutated'))
    with pytest.raises(RuntimeError, match=wid):
        tau_fixtures.cleanup(tmp_path)
    assert store.rows([wid])[wid]['workspace_id'] == wid
    assert (sample / 'keep.txt').read_text() == 'private registered business content'
    assert evidence.read_text() == 'keep evidence'


def test_closing_scope_resumes_original_project_effects_after_release_interruption(tmp_path, monkeypatch):
    from management_portal.resources import project_deletion_effects as effects, project_deletion_plan
    from management_portal.society_service import project_domain
    from tests.support.project_deletion_test_support import _configure_project

    _configure_project(monkeypatch, tmp_path)
    scope = allocate(tmp_path, 'Example')
    store = LifecycleStore()
    store.request_close(scope)
    calls = []
    call = isa_client.call

    def after_restart(actor, instruction, arguments, **options):
        calls.append(instruction)
        if instruction == 'DeleteProject':
            raise InstructionError('instruction.forbidden', 'deleted permission facts')
        return call(actor, instruction, arguments, **options)

    monkeypatch.setattr(isa_client, 'call', after_restart)
    completed = []
    attempts = []

    def recovering(entry):
        attempts.append(entry['deleted_at'])
        if len(attempts) == 1:
            raise RuntimeError('temporarily unavailable')

    monkeypatch.setattr(project_deletion_plan, 'deletion_effects', lambda: [('first', lambda entry: completed.append(entry['project_id'])),
                                                       ('recovering', recovering)])
    original = project_domain.delete_project('Example', 'test-actor')
    assert original['effects']['attempts'] == 0
    # A migrated task can predate the optional directory operation id.
    from management_common.state import deletions
    from management_common.tasks.schema import task_table
    registry = effects.get_registry_store()
    with registry.database.transaction() as conn:
        cause = deletions.get(conn, 'project', 'Example')['cause']
        assert conn.execute(f"UPDATE {task_table()} SET payload=payload #- '{{project,deletion_id}}' "
                            "WHERE task_id=%s AND kind=%s AND attempts=0", (cause, deletions.cleanup_kind('SocietyService'))).rowcount == 1
    key = f'test-release:{scope}:Example'
    with pytest.raises(RuntimeError, match='unfinished owner effects'):
        tau_fixtures._release_resource('Example', key)
    assert 'Example' in store.pending(scope)
    from tests.support.project_deletion_test_support import finish_project_cleanup
    with pytest.raises(RuntimeError, match='temporarily unavailable'):
        finish_project_cleanup('Example', monkeypatch)
    finish_project_cleanup('Example', monkeypatch)
    tau_fixtures._release_resource('Example', key)
    assert calls == ['DeleteProject', 'GetProjectDeletion']
    assert completed == ['Example'] and attempts == [original['deleted_at']] * 2
    receipt = effects.status_for_actor('Example', 'test-actor')
    assert receipt['effects']['status'] == 'complete' and receipt['effects']['attempts'] == 2


@pytest.mark.parametrize('control', ['open', 'released', 'other_scope', 'other_actor', 'other_deleter',
                                     'wrong_generation', 'registered_again'])
def test_scoped_project_effects_refuse_unmatched_receipts(tmp_path, monkeypatch, control):
    from management_portal.resources import project_deletion_effects as effects, project_deletion_plan
    from management_portal.society_service import project_domain
    from tests.support.project_deletion_test_support import _configure_project
    from tests.support.registry_support import write_projects

    _configure_project(monkeypatch, tmp_path)
    scope = allocate(tmp_path, 'Example')
    store = LifecycleStore()
    if control == 'other_scope':
        scope = allocate(tmp_path / 'other', 'Other')
    if control != 'open':
        store.request_close(scope)
    if control == 'released':
        store.released(scope, 'Example')
    original = project_domain.delete_project('Example', 'someone-else' if control == 'other_deleter' else 'test-actor')
    if control == 'registered_again':
        write_projects({'projects': [{'id': 'Example', 'description': 'replacement'}]})
    monkeypatch.setattr(project_deletion_plan, 'deletion_effects', lambda: pytest.fail('no effects may run'))
    with pytest.raises(ValueError):
        effects.resume_scoped_deletion('Example', scope_id=scope,
                                       actor='someone-else' if control == 'other_actor' else 'test-actor',
                                       deleted_at=original['deleted_at'],
                                       deletion_id='previous' if control == 'wrong_generation' else original['deletion_id'])
    from management_common.tasks import store as tasks
    with tasks.database().readonly_snapshot() as conn:
        from management_common.state import deletions
        cause = deletions.get(conn, 'project', 'Example')['cause']
        job = tasks.read_task(conn, 'deletion-cleanup.society', cause)
    assert job['attempts'] == original['effects']['attempts']
    assert job['progress'].get('effects', {}) == original['effects']['completed']


def test_scoped_recovery_over_signed_resource_rpc_finishes_index(tmp_path, monkeypatch):
    import threading
    from unittest.mock import Mock

    from management_portal.resources import get_resource_service
    from management_portal.resources.server import ResourceServiceServer
    from management_portal.resources.transport import ResourceServiceClient
    from management_portal.society_service import project_domain
    from tests.support.project_deletion_test_support import _configure_project
    from tests.support.runtime_configuration_support import configure_runtime

    _configure_project(monkeypatch, tmp_path)
    scope = allocate(tmp_path, 'Example')
    LifecycleStore().request_close(scope)
    deleted = project_domain.delete_project('Example', 'test-actor')
    configure_runtime(signing_key_path=tmp_path / 'rpc.key', component='resource')
    monkeypatch.setattr(ResourceServiceServer, '_start_warmup', lambda self: None)
    monkeypatch.setattr(ResourceServiceServer, '_start_background_maintenance', lambda self: None)
    server = ResourceServiceServer(tmp_path / 'resource.sock', service=get_resource_service(), publisher=Mock())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = ResourceServiceClient(server.socket_path)
        params = {'project_id': 'Example', 'scope_id': scope, 'deleted_at': deleted['deleted_at'],
                  'deletion_id': deleted['deletion_id']}
        with pytest.raises(ValueError):
            client.resume_scoped_project_deletion(**params, actor='other')
        assert client.resume_scoped_project_deletion(**params, actor='test-actor')['status'] == 'pending'
        from tests.support.project_deletion_test_support import finish_project_cleanup
        finish_project_cleanup('Example', monkeypatch)
        effects = client.resume_scoped_project_deletion(**params, actor='test-actor')
        assert effects['status'] == 'complete', effects['errors']
        assert effects['attempts'] == 1 and 'index' in effects['completed']
        assert client.resume_scoped_project_deletion(**params, actor='test-actor') == effects
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
