"""Shared test fixtures for knowledge move."""

from pathlib import Path
from unittest.mock import Mock
import pytest
from knowledge_board_lan import knowledge_backend as kb
from management_portal.resources import knowledge_move as move
from management_portal.resources.directory.registrations import register_owned
from tests.support.knowledge_versioning_test_support import _markdown, KNOWLEDGE_ID


ACTOR = "resident_0123456789ab"


@pytest.fixture
def relocation(tmp_path, monkeypatch):
    projects = {key: {"id": key, "path": str(tmp_path / key)} for key in ("AlignMe", "Destination")}
    for p in projects.values():
        Path(p["path"]).mkdir()
    monkeypatch.setattr(kb, "_parse_projects_yaml", lambda: list(projects.values()))
    monkeypatch.setattr(kb, "_get_tag_config", lambda: (["thinking"], {"thinking": "thinking"}, {}, "test"))
    permissions = Mock(side_effect=lambda actor, instruction, parameter, ids: set(ids))
    monkeypatch.setattr(move.permission_system, "permitted_ids", permissions)
    sync = Mock()
    monkeypatch.setattr(move.permission_system, "sync_resource", sync)
    def create(rid=KNOWLEDGE_ID):
        source = tmp_path / "AlignMe" / "knowledge_base" / "thinking" / (rid + ".md")
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(_markdown().replace(KNOWLEDGE_ID, rid), encoding="utf-8")
        companion = source.parent / rid
        (companion / "history").mkdir(parents=True)
        (companion / "history" / "v1.md").write_text("historical version")
        (companion / "diagram.bin").write_bytes(b"\0\xffimage")
        register_owned("knowledge", rid, [source, companion])
        return source
    source = create()
    payload = {"items": [{"resource_id": KNOWLEDGE_ID, "expected_version": 3}]}
    return source, payload, create, permissions, sync


def invoke(payload, callback=None):
    return move.move_knowledge("Destination", payload, actor=ACTOR, project_batch=callback or Mock())
