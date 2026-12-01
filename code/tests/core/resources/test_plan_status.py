""":importance: P2
:module: workflow.knowledge
"""
from unittest import mock

import pytest

from knowledge_board_lan import knowledge_backend
from knowledge_board_lan.knowledge_mutation_contracts import update_contract
from management_portal.resources.providers import knowledge
from tests.support.knowledge_versioning_test_support import KNOWLEDGE_ID, _markdown, _frontmatter


def plan(tmp_path, kind="plan", status=""):
    path = tmp_path / "item.md"
    text = _markdown().replace("links: {}", "links: {}\ncustom: 'keep me'")
    if status:
        text = text.replace("links: {}", f"links: {{}}\nstatus: {status}", 1)
    path.write_text(text)
    record = {"address": KNOWLEDGE_ID, "kb_id": KNOWLEDGE_ID, "type": kind,
              "path": str(path), "selected_path": str(path), "selected_file_id": "primary"}
    return path, record


def update(record, payload):
    with mock.patch.object(knowledge_backend, "resolve_item_address", return_value=record), \
            mock.patch("management_portal.resources.content_changes.record_text_change"):
        return knowledge._update_knowledge(KNOWLEDGE_ID, payload, actor="resident_0123456789ab")


@pytest.mark.parametrize("status", ["implemented", "obsolete"])
def test_plan_status_update_changes_only_status(tmp_path, status):
    """把 Plan 标为已实现或已过时，只改 status 与版本记录"""
    path, record = plan(tmp_path)
    before = _frontmatter(path.read_text())
    update(record, {"status": status, "expected_version": 3})
    after = _frontmatter(path.read_text())
    assert after["status"] == status
    assert after["custom"] == "keep me"
    assert after["version"]["number"] == before["version"]["number"] + 1
    assert {k: v for k, v in before.items() if k not in ("version",)} == {
        k: v for k, v in after.items() if k not in ("version", "status")}


@pytest.mark.parametrize("payload", [{"body": "# New\n"}, {"status": "implemented"}, {"status": "obsolete"}])
@pytest.mark.parametrize("status", ["implemented", "obsolete"])
def test_finished_plan_rejects_every_update(tmp_path, status, payload):
    """已实现或已过时的 Plan 拒绝任何更新"""
    path, record = plan(tmp_path, status=status)
    before = path.read_text()
    with pytest.raises(ValueError, match="不再更新"):
        update(record, payload)
    assert path.read_text() == before


@pytest.mark.parametrize("payload", [{"status": "open"}, {"status": ""}, {"status": "implemented", "body": "x"}])
def test_plan_status_accepts_only_finished_values(tmp_path, payload):
    """Plan 的 status 只接受 implemented 与 obsolete，且不能与正文同给"""
    path, record = plan(tmp_path)
    before = path.read_text()
    with pytest.raises(ValueError):
        update(record, payload)
    assert path.read_text() == before


def test_status_update_is_limited_to_plans(tmp_path):
    """其他知识类型不通过 status 更新"""
    path, record = plan(tmp_path, kind="thinking")
    before = path.read_text()
    with pytest.raises(ValueError, match="Plan"):
        update(record, {"status": "implemented"})
    assert path.read_text() == before


def test_only_plan_contract_offers_status():
    """只有 Plan 的更新接口声明 status"""
    assert "status" in update_contract("plan")["properties"]
    assert update_contract("plan")["properties"]["status"]["enum"] == ["implemented", "obsolete"]
    assert "status" not in update_contract("thinking")["properties"]


@pytest.mark.parametrize("status", ["implemented", "obsolete"])
def test_wall_creates_no_review_points_for_finished_plans(status):
    """WALL 不为已实现或已过时的 Plan 生成审阅点"""
    from management_portal.features.wall.documents import Source, parse_points
    source = Source("plan.md", "Plan", "Core", "improvement")
    text = "---\nkb_id: plan_0123456789ab\ntype: plan\nstatus: %s\n---\n# Plan\n\n一个有内容的计划。\n" % status
    assert parse_points(source, text) == []
    assert parse_points(source, text.replace(f"status: {status}\n", ""))
