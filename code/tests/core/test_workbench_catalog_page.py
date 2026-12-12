"""The Workbench directory page rendered by its production script in Chromium.

:design: decision_f67ae5e70793


:module: platform.core
"""
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest


def test_workbench_team_directory_preserves_caller_scope_and_batch_limit(monkeypatch):
    """目录卡片透传用户与团队范围，空范围不能退化成全量，超限在进入服务前拒绝。"""
    from management_portal.hatg.catalog.native_views import DECLARATIONS
    from management_portal.web import native_view_isa

    declaration = next(d for d in DECLARATIONS if d.name == "GetLineageDirectory")
    calls = []

    def list_lineages(actor, *, team_lineage_ids=None):
        calls.append((actor, team_lineage_ids))
        return {"lineages": ["all"] if team_lineage_ids is None else team_lineage_ids}

    monkeypatch.setattr(native_view_isa.web_clients, "lineage_domain", SimpleNamespace(list_lineages=list_lineages))

    def read(**arguments):
        declaration.validate_arguments(arguments)
        invocation = SimpleNamespace(caller="viewer", arguments=arguments)
        return native_view_isa.HANDLERS[declaration.name](invocation)["lineages"]

    team_ids = [f"lineage_{i:012x}" for i in range(128)]
    assert read() == ["all"]
    assert read(team_lineage_ids=[]) == []
    assert read(team_lineage_ids=team_ids) == team_ids
    with pytest.raises(ValueError):
        read(team_lineage_ids=[*team_ids, "lineage_ffffffffffff"])
    assert calls == [("viewer", None), ("viewer", []), ("viewer", team_ids)]


def test_workbench_directory_groups_cards_by_project_and_reads_teams_later():
    """工作台目录按 Project 分组显示卡片，团队状态随后读取，草稿、发布与内置入口分别标注

    真实 portal_workbench_catalog.mjs 在 Chromium 中渲染：标题与统计行、按 Project 分组及收藏组、打开与设置入口、草稿与已发布版本标记；
    团队信息先显示正在读取，读到后显示成员数、工作与排队数量和活跃度，读取失败时说明暂不可读，内置入口不带发布状态。

    :module: workbench.panels
    """
    script = Path(__file__).with_name("javascript") / "workbench_catalog.cjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr
