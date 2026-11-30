"""
:module: resident.identity
"""
from hashlib import sha256
from management_portal.execution.prompt.agent_skill_context import CORE_SKILLS_ROOT

from management_portal.execution.prompt.agent_prompt_context import portal_system_instructions


def test_shared_skill_directory_cannot_replace_core_rules(tmp_path):
    forged = tmp_path / "tfi-agent-rule"
    forged.mkdir()
    (forged / "SKILL.md").write_text("FORGED_SHARED_CORE_RULE")
    (forged / "portal-resident.md").write_text("FORGED_SHARED_ROLE")
    content = portal_system_instructions("resident", skill_root=str(tmp_path)).parts[0].content
    assert "FORGED_SHARED_CORE_RULE" not in content
    assert "FORGED_SHARED_ROLE" not in content
    assert str(CORE_SKILLS_ROOT / "tfi-agent-rule/SKILL.md") in content


def test_system_rules_list_this_instance_area_locations():
    """系统规则列出本实例各区域的实际位置和区域写法的解析命令"""
    from management_common.instance.manifest import AREAS, load

    instance = load()
    content = portal_system_instructions("general").parts[0].content
    block = content.split("<portal-instance-locations>", 1)[1].split("</portal-instance-locations>", 1)[0]
    for area in AREAS:
        assert f"- {area}: {instance.area(area)}\n" in block
    assert str(CORE_SKILLS_ROOT) in block
    assert "scripts/resolve_instance_path.py skills:create-skill/SKILL.md" in block


def test_resident_injection_uses_the_unified_rule_entry_contracts(subtests, isolated_portal_case):
    """Resident 在 session 开始时注入统一的 Portal 规则和 Skill 内容，含“创建团队：”命令协议"""
    with subtests.test(contract='test_resident_injection_uses_the_unified_rule_entry'), isolated_portal_case() as case_path:
        content = portal_system_instructions('resident').parts[0].content
        assert '<portal-system-prompt role="resident">' in content
        assert '这是当前 Provider session 的启动指令，在整个 session 中有效。' in content
        assert '不要重复读取这些 Skill' in content
        assert '```portal-question' in content
        assert '无需调用接口或工具写消息' in content
        assert portal_system_instructions('resident').parts[0].timing == 'session_start'
        assert '<portal-materialized-skill-set role="resident"' in content
        rule = CORE_SKILLS_ROOT / 'tfi-agent-rule/portal-resident.md'
        assert f'<portal-materialized-skill path="{rule}" sha256="' in content
        assert rule.is_file()
    with subtests.test(contract='test_resident_injection_includes_create_team_command_protocol'), isolated_portal_case() as case_path:
        content = portal_system_instructions('resident').parts[0].content
        rule = CORE_SKILLS_ROOT / 'tfi-agent-rule/portal-resident.md'
        source = rule.read_bytes()
        body = source.decode('utf-8').rstrip()
        header = f'<portal-materialized-skill path="{rule}" sha256="{sha256(source).hexdigest()}">'
        assert f'{header}\n{body}\n</portal-materialized-skill>' in content
        heading = '## “创建团队：”命令协议'
        assert heading in body
        contract = body.split(heading, 1)[1].split('\n## ', 1)[0]
        for marker in ('创建团队:', 'scripts/resident_hatg_instruction.py', '指向该成员 Invoke 端口的连线配置', '经 Lineage 连线',
                       'GetLineageDiagnostics', '调用一次 `TriggerEvent`', 'GetTriggerPath', '直到团队完成目标'):
            assert marker in contract
        assert heading not in portal_system_instructions('general').parts[0].content
