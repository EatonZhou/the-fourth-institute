':module: platform.core'
from management_portal.society_service.shared import agent_context_selection as owner
import pytest
from tests.support.agent_context_selection_test_support import select_context_areas
from tests.support.permission_test_support import permissions


def test_context_options_use_host_paths_and_cache_scan(monkeypatch, tmp_path):
    """上下文选项使用主机路径并在缓存过期后重新扫描"""
    skills = tmp_path / 'Skills'
    marker = skills / 'example' / 'SKILL.md'
    marker.parent.mkdir(parents=True)
    marker.write_text('# Example\nUseful skill')
    select_context_areas(monkeypatch, skills=skills, lineages=tmp_path / 'Agents')
    now = [120.0]
    monkeypatch.setattr(owner.time, 'monotonic', lambda: now[0])
    owner._cached_options.cache_clear()
    first = owner.list_options()
    assert first['skills'][0]['path'] == str(marker.parent)
    first['skills'][0]['name'] = 'mutated'
    marker.write_text('# Changed\nUpdated skill')
    assert owner.list_options()['skills'][0]['name'] == 'Example'
    now[0] += 60
    assert owner.list_options()['skills'][0]['name'] == 'Changed'


def test_message_selection_never_discovers_options(monkeypatch, tmp_path):
    """解析消息选择只读取所选上下文且不枚举可选项"""
    skills = tmp_path / 'Skills'
    marker = skills / 'third-party' / 'example' / 'SKILL.md'
    marker.parent.mkdir(parents=True)
    marker.write_text('# Selected\nUseful skill')
    select_context_areas(monkeypatch, skills=skills)
    monkeypatch.setattr(owner, 'list_options', lambda: pytest.fail('message enumerated options'))
    monkeypatch.setattr(owner, '_personal_folders', lambda: pytest.fail('unselected Agents queried'))
    captured = []
    monkeypatch.setattr(owner, 'resolve_resource_references',
                        lambda refs, **kw: captured.append((refs, kw)) or [])
    assert owner.resolve({}, actor='sender', content='resource_0123456789ab')['skills'] == []
    assert captured[-1][1] == {'actor': 'sender', 'content': 'resource_0123456789ab'}
    selected = owner.resolve({'skills': ['third-party/example', {'path': str(marker.parent)}]})
    assert [item['id'] for item in selected['skills']] == ['third-party/example']
    assert selected['skills'][0]['name'] == 'Selected'
    marker.write_text('# Updated\nChanged')
    assert owner.resolve({'skills': ['third-party/example']})['skills'][0]['name'] == 'Updated'
    with pytest.raises(ValueError, match='无效'):
        owner.resolve({'skills': ['missing']})


def test_selected_context_rejects_private_and_outside_paths(monkeypatch, tmp_path):
    """选定上下文拒绝私有目录及越界路径"""
    agents = tmp_path / 'Agents'
    agents.mkdir()
    private = agents / 'personal'
    private.mkdir()
    (private / 'README.md').write_text('# Private')
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'README.md').write_text('# Outside')
    (agents / 'escape').symlink_to(outside, target_is_directory=True)
    select_context_areas(monkeypatch, lineages=agents)
    monkeypatch.setattr(owner, '_personal_folders', lambda: [(str(private), 'lineage_private', 'owner')])
    monkeypatch.setattr(owner, 'resolve_resource_references', lambda *a, **kw: [])
    for item in ['personal', 'escape', '../outside']:
        with pytest.raises(ValueError, match='无效'):
            owner.resolve({'agents': [item]})


def test_context_isa_returns_the_shared_catalog_under_the_callers_permission(permissions, monkeypatch, tmp_path):
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    from management_portal.permission_system.engine.model import DENY
    from management_portal.society_service.isa import build_kernel

    agents = tmp_path / 'agents'
    skills = tmp_path / 'skills'
    for directory, marker in [(agents / 'team', 'README.md'), (agents / 'personal', 'README.md'),
                              (skills / 'notes', 'SKILL.md')]:
        directory.mkdir(parents=True)
        (directory / marker).write_text('# ' + directory.name)
    select_context_areas(monkeypatch, skills=skills, lineages=agents)
    monkeypatch.setattr(owner, '_personal_folders', lambda: [(str(agents / 'personal'), 'lineage_private', 'bob')])
    permissions.users('alice')
    kernel = build_kernel()
    kernel.store.install()
    name = 'ListAgentContextOptions'
    caller = InstructionContext(caller='alice', entry='web')
    result = kernel.execute(InstructionCall(name, {}), caller)
    assert result.status == 'committed', result.error
    assert result.result == owner.list_options()
    assert [item['id'] for item in result.result['agents']] == ['team']
    assert [item['id'] for item in result.result['skills']] == ['notes']

    permissions.grant('alice', '@shared', '@viewer', effect=DENY)
    denied = kernel.execute(InstructionCall(name, {}), caller)
    assert denied.error['code'] == 'instruction.not_found'
    assert not denied.result
