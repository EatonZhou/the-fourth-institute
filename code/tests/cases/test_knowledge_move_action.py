"""The public MoveKnowledgeItems instruction moves registered Knowledge through the live index.

:module: workflow.knowledge
"""
from tests.cases.knowledge_move_action_test_support import (
    ACTOR,
    move_service,
)
from pathlib import Path
import hashlib
import time
from unittest.mock import Mock

import pytest

from management_portal import permission_system
from management_portal.hatg import catalog
from management_portal.hatg.contracts import InstructionCall, InstructionContext
from management_portal.hatg.kernel import Invocation
from management_portal.resources import isa
from management_portal.resources.directory_registrations import register_owned
from tests.cases.permission_test_support import Fact, permissions  # noqa: F401





def test_public_action_moves_17_and_immediately_resolves_original_ids(move_service, permissions, monkeypatch):
    service, index, items, records = move_service
    permissions.grant(ACTOR, "AlignMe")
    permissions.grant(ACTOR, "Destination")
    before = {r["resource_id"]: Path(r["path"]).read_text().split("---", 2)[2] for r in records}
    apply = Mock(wraps=index.store.apply_batch)
    monkeypatch.setattr(index.store, "apply_batch", apply)
    monkeypatch.setattr(index, "refresh", Mock(side_effect=AssertionError("must not queue a scan")))
    arguments = {"project_id": "Destination", "items": items}
    declaration = catalog.declaration("MoveKnowledgeItems")
    invocation = Invocation(declaration, InstructionCall(instruction="MoveKnowledgeItems", arguments=arguments),
                            InstructionContext(caller=ACTOR, entry="harness"), "inst_res_0123456789abcdefabcd")
    started = time.perf_counter()
    result = isa.move_knowledge_items(invocation)
    elapsed = time.perf_counter() - started
    assert result["status"] == "completed", result.get("error")
    assert result["projected"] and not result["pending"] and len(result["committed"]) == 17
    assert apply.call_count == 1
    for old in records:
        rid = old["resource_id"]
        resolved = service.resolve(rid, actor=ACTOR)
        path = Path(resolved["resolved_path"])
        assert "Destination" in path.parts
        assert not Path(old["path"]).exists()
        assert path.read_text().split("---", 2)[2] == before[rid]
        assert (path.parent / rid / "image.png").read_bytes() == b"test image bytes"
        assert permissions.store.paths("R", [rid])[rid][-2:] == ["Destination", rid]
    replay = isa.move_knowledge_items(invocation)
    assert replay["status"] == "completed"
    assert apply.call_count == 1
    assert {r["version"]["number"] for r in replay["committed"]} == {4}
    print(f"public knowledge.move: 17 resources in {elapsed:.3f}s, one live index write")


@pytest.mark.parametrize("grant", ["AlignMe", "Destination"])
def test_source_and_target_permissions_are_required_before_any_move(move_service, permissions, grant):
    service, _index, items, records = move_service
    permissions.grant(ACTOR, grant)
    with pytest.raises(PermissionError):
        service.move_knowledge_items("Destination", items, actor=ACTOR)
    assert all(Path(r["path"]).is_file() for r in records)
    assert not (Path(records[0]["path"]).parents[3] / "Destination" / "knowledge_base").exists()


def test_public_mixed_move_preserves_original_ids_attachments_and_permissions(move_service, permissions, monkeypatch):
    service, index, items, records = move_service
    permissions.grant(ACTOR, "AlignMe")
    permissions.grant(ACTOR, "Destination")
    source_project = Path(records[0]["path"]).parents[2]
    skill_records = []
    for package, rid in ((False, "skill_2a6c9d0f3b71"), (True, "skill_1c6e8f2a9b3d")):
        root = source_project / "knowledge_base" / "skill" / (rid if package else rid + ".md")
        path = root / "docs" / "instructions.md" if package else root
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\n{'id' if package else 'kb_id'}: {rid}\nproject: AlignMe\n---\n# Writing\n")
        if package:
            (root / "skill.yaml").write_text("primary_file: docs/instructions.md\n")
            (root / "attachment.bin").write_bytes(b"reference payload")
        register_owned("knowledge", rid, [root])
        permissions.place(Fact("skill", rid, {"project": "AlignMe"}))
        skill_records.append({"resource_id": rid, "resource_type": "skill", "path": str(path),
                              "content_root": str(root if package else path.parent),
                              "single_file": not package, "project": "AlignMe", "project_ids": ["AlignMe"]})
        items.append({"resource_id": rid, "expected_version": hashlib.sha256(path.read_bytes()).hexdigest()})
    index.project_relocated(skill_records)
    apply = Mock(wraps=index.store.apply_batch)
    monkeypatch.setattr(index.store, "apply_batch", apply)
    result = service.move_knowledge_items("Destination", items[-3:], actor=ACTOR)
    assert result["status"] == "completed", result.get("error")
    assert apply.call_count == 1
    for record in result["committed"]:
        rid = record["resource_id"]
        resolved = service.resolve(rid, actor=ACTOR)
        assert Path(resolved["resolved_path"]) == Path(record["path"])
        assert permissions.store.paths("R", [rid])[rid][-2:] == ["Destination", rid]
        assert service.get(rid, actor=ACTOR)["attributes"]["project_ids"] == ["Destination"]
        if rid.startswith("skill_"):
            content, _kind, _metadata = service.read_content(rid, actor=ACTOR)
            assert hashlib.sha256(content).hexdigest() == record["version"]
    attachment, _kind, _meta = service.read_content("skill_1c6e8f2a9b3d/file/attachment.bin", actor=ACTOR)
    assert attachment == b"reference payload"
    assert all(not Path(record["path"]).exists() for record in skill_records)
