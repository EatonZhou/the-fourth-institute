"""
:importance: P3
:design: decision_3ece26686464


:module: workflow.knowledge
"""
from __future__ import annotations

import copy
from types import SimpleNamespace
import hashlib
import json

import pytest

from knowledge_board_lan import knowledge_versions
from management_common.execution.association import execution_scope
from management_portal.resources.errors import ResourceVersionConflict
from tests.support.knowledge_versioning_test_support import ACTOR, KNOWLEDGE_ID, _frontmatter, version_case


@pytest.mark.parametrize("text", ["# Only body\n", "---\n{}\n---\n# Empty header",
                                  "---\nversion: [\n---\n# Invalid YAML"])
def test_versioned_primary_rejects_header_loss_without_write_or_receipt(version_case, monkeypatch, text):
    """带版本的主文件更新丢失或损坏 front matter 时被拒绝，不写文件也不留回执

    :design-point:"""
    primary, original, _, store, service, _ = version_case
    primary.write_text(original)
    from management_portal.resources import content_changes
    monkeypatch.setattr(content_changes, "service_ports", lambda: SimpleNamespace(
        execution_status=lambda *a, **k: {"status": "running", "request": {"agent_id": ACTOR}}))
    # The public writer rejects the removed project metadata first. The
    # version owner independently rejects the same incomplete document.
    with pytest.raises(ValueError, match="complete Markdown"):
        knowledge_versions.stamp_knowledge_version(text, previous_text=original)
    with execution_scope("execution-rejected"):
        with pytest.raises(ValueError, match="MoveKnowledgeItems"):
            service.update(KNOWLEDGE_ID, {"text": text, "expected_version": 14}, actor=ACTOR)
    assert primary.read_text() == original
    assert not store.for_execution("execution-rejected", ACTOR)
    service._index().project_updated.assert_not_called()


def test_normal_primary_update_uses_server_version_and_creation_audit(version_case):
    """正常更新主文件时版本号由服务端递增，提交内容不能改写版本号和创建者

    :design-point:"""
    primary, original, _, _, service, _ = version_case
    primary.write_text(original)
    proposal = original.replace("number: 14", "number: 99999")
    proposal = proposal.replace('user: "sample_admin"', 'user: "forged"')
    updated = service.update(KNOWLEDGE_ID, {"text": proposal, "expected_version": 14}, actor=ACTOR)
    service._index().project_updated.assert_called_once_with("thinking", updated)
    version = _frontmatter(updated["text"])["version"]
    assert version["number"] == 15
    assert version["created_by"] == _frontmatter(original)["version"]["created_by"]
    assert version["updated_by"] == {"user": "", "agent": ACTOR}
    # Omitting only the version block in otherwise complete Markdown is safe:
    # the writer still advances from its locked server-owned predecessor.
    proposal = knowledge_versions._replace_frontmatter_block(updated["text"], "version", [])
    assert service.update(KNOWLEDGE_ID, {"text": proposal}, actor=ACTOR)["version"]["number"] == 16
    assert knowledge_versions.stamp_knowledge_version("# Unversioned text\n") == "# Unversioned text\n"


def test_proof_from_old_version_cannot_restore_or_pin_content():
    from management_portal.resources.providers import knowledge
    with pytest.raises(ValueError,match="unsupported Knowledge update fields"):
        knowledge._update_knowledge(KNOWLEDGE_ID, {"text":"private body","version_recovery_change_ids":["old"]}, actor=ACTOR)
