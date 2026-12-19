"""
:module: security.network-boundary
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from management_portal.society_service.lineage import access_policy as lineage_access_policy; from management_portal.society_service.resident import domain_host as resident_domain_host, workspace_domain as resident_workspace_domain; from management_portal.society_service import workspace_domain
from management_portal.society_service.state_store import get_lineage_data_store
from management_portal.resources.workspace.store import get_workspace_store


def _resident_owning(workspace: Path) -> None:
    """A live Resident whose owned Workspace is the given directory."""
    def seed(connection):
        workspace_id = get_workspace_store().ensure('workspace_5ec000000001', str(workspace), connection=connection)
        connection.execute('INSERT INTO residents(resident_id, owned_workspace_id) VALUES (%s, %s)',
                           ('resident_5ec000000001', workspace_id))
    get_lineage_data_store().database.write(seed)


def test_workspace_link_requires_actor_bound_workspace_contracts(monkeypatch, tmp_path, subtests, isolated_portal_case):
    """Workspace 文件链接按调用者对路径所属 Workspace 的 ReadResource / UpdateWorkspaceFile 判定可读或可写，符号链接按真实目标鉴权"""
    with subtests.test(contract='test_workspace_link_requires_actor_bound_workspace'), isolated_portal_case() as case_path:
        with monkeypatch.context() as monkeypatch:
            tmp_path = case_path
            workspace = tmp_path / 'workspace'
            workspace.mkdir()
            target = workspace / 'note.txt'
            target.write_text('private', encoding='utf-8')
            _resident_owning(workspace)
            # Instructions passing on the Workspace holding the file: the read one reads, the write one also writes.
            passes = {'owner': {'ReadResource', 'UpdateWorkspaceFile'}, 'viewer': {'ReadResource'}}
            monkeypatch.setattr('management_portal.permission_system.permitted', lambda actor, instruction, parameter, ids, **_options: [
                (item, instruction in passes.get(actor, ()) and item.startswith('workspace_')) for item in ids])
            with pytest.raises(PermissionError):
                workspace_domain.get_workspace_link_file(str(target), 'stranger')
            preview = workspace_domain.get_workspace_link_file(str(target), 'viewer')
            assert preview['content'] == 'private'
            assert preview['file_address'] == '' and preview['allows'] == {'UpdateWorkspaceFile': False}
            preview = workspace_domain.get_workspace_link_file(str(target), 'owner')
            assert preview['content'] == 'private'
            assert preview['file_address'] == 'workspace_5ec000000001/file/note.txt'
            # The save button asks UpdateWorkspaceFile, the instruction it runs.
            assert preview['allows'] == {'UpdateWorkspaceFile': True}
    with subtests.test(contract='test_shared_collaboration_file_is_open_to_authenticated_actors_without_resident_scan'), isolated_portal_case() as case_path:
        with monkeypatch.context() as monkeypatch:
            tmp_path = case_path
            shared_root = tmp_path / 'shared-skills'
            shared_root.mkdir()
            target = shared_root / 'rules.md'
            target.write_text('before', encoding='utf-8')
            monkeypatch.setattr(workspace_domain, 'SHARED_COLLABORATION_ROOTS', (shared_root,))
            monkeypatch.setattr(resident_domain_host.resident_lineage, 'all', lambda: (_ for _ in ()).throw(AssertionError('Resident scan is forbidden')))
            with pytest.raises(PermissionError, match='authenticated actor'):
                workspace_domain.get_workspace_link_file(str(target), '')
            preview = workspace_domain.get_workspace_link_file(str(target), 'portal-user')
            assert preview['content'] == 'before'
            # Saving needs a Workspace address; this root is in no registered Workspace.
            assert preview['file_address'] == '' and preview['allows'] == {'UpdateWorkspaceFile': False}
    with subtests.test(contract='test_workspace_link_authorizes_resolved_target'), isolated_portal_case() as case_path:
        with monkeypatch.context() as monkeypatch:
            tmp_path = case_path
            workspace = tmp_path / 'workspace'
            workspace.mkdir()
            target = workspace / 'target.txt'
            target.write_text('target', encoding='utf-8')
            alias = tmp_path / 'alias'
            alias.symlink_to(workspace, target_is_directory=True)
            link = workspace / 'link.txt'
            link.symlink_to(target)
            _resident_owning(workspace)
            monkeypatch.setattr('management_portal.permission_system.permitted', lambda actor, instruction, parameter, ids, **_options: [
                (item, actor == 'reader' and instruction == 'ReadResource' and item == 'workspace_5ec000000001') for item in ids])
            for spelling in (link, alias / 'link.txt'):
                assert workspace_domain.resolve_workspace_link_file_path(str(spelling), actor='reader') == target
                preview = workspace_domain.get_workspace_link_file(str(spelling), 'reader')
                assert preview['content'] == 'target' and preview['file_address'] == ''
                with pytest.raises(PermissionError):
                    workspace_domain.get_workspace_link_file(str(spelling), 'stranger')
            outside = tmp_path / 'unregistered.txt'
            outside.touch()
            outgoing = workspace / 'outgoing'
            outgoing.symlink_to(outside)
            with pytest.raises(PermissionError):
                workspace_domain.resolve_workspace_link_file_path(str(outgoing), actor='reader')


def test_unregistered_file_is_read_only_and_does_not_override_a_workspace(tmp_path, monkeypatch):
    """绝对路径读取使用真实对象，登记目录、私密状态和写入不能借用未登记文件的权限。"""
    target = tmp_path / 'preview.txt'
    target.write_text('temporary', encoding='utf-8')
    checks = []

    def permitted(actor, instruction, parameter, ids, **_options):
        checks.append((actor, instruction, parameter, list(ids)))
        return [(item, not item.startswith('workspace_')) for item in ids]

    monkeypatch.setattr('management_portal.permission_system.permitted', permitted)
    result = workspace_domain.get_workspace_link_file(f'file://{target}:1:2', 'reader')
    assert result['content'] == 'temporary' and result['file_address'] == ''
    assert result['allows'] == {'UpdateWorkspaceFile': False}
    assert checks == [('reader', 'ReadResource', 'address', [str(target.resolve())])]
    with pytest.raises(PermissionError):
        resident_domain_host.ResidentDomainHost.authorize_workspace_path(target, 'reader', write=True)
    with pytest.raises(PermissionError):
        workspace_domain.resolve_workspace_link_file_path(str(target), actor='')
    with pytest.raises(FileNotFoundError):
        workspace_domain.get_workspace_link_file(str(tmp_path / 'missing.txt'), 'reader')

    private = tmp_path / '.env'
    private.write_text('fixture')
    state = tmp_path / 'instance-data'
    state.mkdir()
    internal = state / 'internal.txt'
    internal.write_text('fixture')
    portal_path = workspace_domain.portal_path
    monkeypatch.setattr(workspace_domain, 'portal_path', lambda key: state if key == 'database' else portal_path(key))
    registered = tmp_path / 'workspace'
    registered.mkdir()
    _resident_owning(registered)
    note = registered / 'note.txt'
    note.write_text('protected')
    alias = tmp_path / 'alias.txt'
    alias.symlink_to(note)
    for path in (tmp_path, private, internal, alias):
        with pytest.raises(PermissionError):
            workspace_domain.get_workspace_link_file(str(path), 'reader')
        with pytest.raises(PermissionError):
            workspace_domain.resolve_workspace_link_file_path(str(path), actor='reader')
    assert checks[-1][-1] == ['workspace_5ec000000001']


def test_an_absolute_path_belongs_to_the_deepest_workspace_or_shared_folder_holding_it(isolated_portal_case, monkeypatch):
    """绝对路径归属于包含它的最深一层已登记 Workspace；不在任何 Workspace 内时归属共享协作目录

    权限按这个对象判定（decision_b820faf42218 §5.5）：Workspace 嵌套时取最深的一层，已删除的 Workspace 不算；
    个人 AMA 的目录本身也是一个对象，归属其所有者；既不在 Workspace、AMA 目录也不在共享协作目录里的路径没有归属。
    """
    with isolated_portal_case() as case_path:
        def seed(connection):
            store = get_workspace_store()
            store.ensure('workspace_5ec000000002', str(case_path / 'outer'), connection=connection)
            store.ensure('workspace_5ec000000003', str(case_path / 'outer' / 'inner'), connection=connection)
            store.ensure('workspace_5ec000000004', str(case_path / 'outer' / 'inner' / 'gone'), connection=connection)
            store.mark_deleted("workspace_5ec000000004", deleted_at="2026-10-08T00:00:00Z",
                               deleted_by="alice", connection=connection)
        get_lineage_data_store().database.write(seed)
        ama = case_path / 'personal' / 'lineage_5ec000000009'
        monkeypatch.setattr(lineage_access_policy, 'personal_folders', lambda: [(str(ama), 'lineage_5ec000000009', 'alice')])
        place = lineage_access_policy.path_resource
        assert place(str(case_path / 'outer' / 'a.md')) == (str(case_path / 'outer'), 'workspace_5ec000000002', '')
        assert place(str(case_path / 'outer' / 'inner' / 'gone' / 'b.md'))[1] == 'workspace_5ec000000003'
        assert place(str(ama / 'resident.md')) == (str(ama), 'lineage_5ec000000009', 'alice')
        shared = case_path / 'skills'
        assert place(str(shared / 'x' / 'SKILL.md'), shared_roots=(shared,)) == (str(shared), str(shared), '')
        assert place(str(case_path / 'elsewhere.md')) is None


def test_portal_workflow_actions_are_immutable_shas() -> None:
    """GitHub 工作流引用的 action 都固定到完整的提交 SHA"""
    workflows = Path(".github/workflows")
    refs = re.findall(r"uses:\s*[^\s@]+@([^\s#]+)", "\n".join(
        path.read_text(encoding="utf-8") for path in workflows.glob("*.yml")
    ))
    assert all(re.fullmatch(r"[0-9a-f]{40}", ref) for ref in refs)
