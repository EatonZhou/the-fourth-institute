"""Runtime entry points accept only canonical names and never rewrite data.

:module: operations.runtime
"""
from copy import deepcopy
import importlib

import pytest

from management_portal.execution.prompt import agent_skill_context as skills
from management_portal.resources.collaboration_registry import CollaborationDescriptorStore
from scripts import check_portal_architecture as architecture
from scripts import resident_hatg_instruction as client


@pytest.mark.parametrize("namespace", ["archive", "tfi"])
@pytest.mark.parametrize("field", ["status", "deleted_at", "source_fingerprint"])
def test_legacy_event_fields_cannot_be_published(namespace, field):
    value = {"schema": namespace + ".collaboration-descriptor.v2",
             "resource_id": "resident_0123456789ab", field: "historical"}
    before = deepcopy(value)
    with pytest.raises(ValueError):
        CollaborationDescriptorStore().normalize(value)
    assert value == before


@pytest.mark.parametrize("execution_id", ["execution-fixture", ""])
def test_instruction_client_only_emits_canonical_execution_header(monkeypatch, execution_id):
    monkeypatch.setattr(client, "_token", lambda resident: "fixture-token")
    monkeypatch.setattr(client, "execution_context", lambda: {"execution_id": execution_id})
    monkeypatch.delenv("PORTAL_EXECUTION_ID", raising=False)
    monkeypatch.setenv("ARCHIVE_EXECUTION_ID", "deleted-value")
    request = client._request("resident_0123456789ab", {"instruction": "GetMessage"}, accept="application/json")
    headers = {key.lower(): value for key, value in request.header_items()}
    assert headers.get("x-portal-execution-id", "") == execution_id
    assert "x-archive-execution-id" not in headers
    assert headers["authorization"] == "Bearer fixture-token"


def test_instruction_client_keeps_canonical_environment_fallback(monkeypatch):
    monkeypatch.setattr(client, "_token", lambda resident: "fixture-token")
    monkeypatch.setattr(client, "execution_context", lambda: {})
    monkeypatch.setenv("PORTAL_EXECUTION_ID", "execution-environment")
    request = client._request("resident_0123456789ab", {}, accept="application/json")
    assert dict(request.header_items())["X-portal-execution-id"] == "execution-environment"


def test_skill_name_is_canonical_and_keeps_root_and_stale_cache(tmp_path):
    for name, text in (("tfi-agent-rule", "Canonical rule"), ("archive-rule", "Deleted rule")):
        path = tmp_path / name
        path.mkdir()
        (path / "SKILL.md").write_text(text)
    importlib.reload(skills)
    assert skills.PORTAL_SYSTEM_SKILL == "tfi-agent-rule"
    result = skills.materialize_portal_skills("general", skill_root=str(tmp_path))
    assert "Canonical rule" in result.content and "Deleted rule" not in result.content
    assert skills.materialize_portal_skills("general", skill_root=str(tmp_path),
                                           system_skill_name="tfi-agent-rule") == result
    with pytest.raises(ValueError, match="tfi-agent-rule"):
        skills.materialize_portal_skills("general", skill_root=str(tmp_path), system_skill_name="archive-rule")
    (tmp_path / "tfi-agent-rule" / "SKILL.md").unlink()
    stale = skills.materialize_portal_skills("general", skill_root=str(tmp_path))
    assert stale.status == "stale" and stale.sources == result.sources
    importlib.reload(skills)


def test_architecture_uses_current_root_without_deleted_source_prefixes(tmp_path):
    assert architecture.source_path(str(tmp_path / "module.py") + ":12#symbol", tmp_path) == "module.py"
    assert architecture.source_path("module.py:12", tmp_path) == "module.py"
    assert architecture.source_reference("/archive/source/module.py:12", tmp_path) == (
        "external_path", "/archive/source/module.py")
