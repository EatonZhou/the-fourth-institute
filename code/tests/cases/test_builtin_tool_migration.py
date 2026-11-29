"""Tool resource and Society configuration cutover on the isolated database.

:module: resource.service
"""
import json

import pytest

from management_common.json_columns import json_value
from management_portal.resources import tool_migration, tool_store
from management_portal.resources.providers import tool
from tests.cases.test_conversation_projection_authority import RESIDENT, _repository


@pytest.mark.parametrize("deleted", [False, True], ids=["active", "retained"])
def test_offline_module_cutover_and_atomic_retry(tmp_path, monkeypatch, deleted):
    old = {"tool_000000000001": ("hatg_instruction", "hatg_instruction"),
           "tool_000000000002": ("pulse.read", "GetPulse"),
           "tool_000000000003": ("pulse.publish", "PublishPulseItem")}
    definitions = {}
    for module, ops in (("hatg_instruction", ["hatg_instruction"]), ("pulse", ["GetPulse", "PublishPulseItem"])):
        definitions["builtin:" + module] = {"title": module, "name": module, "usage": "example",
            "description": module, "mount": {"type": "builtin", "name": module}, "capabilities": ops}
    monkeypatch.setattr(tool, "module_definitions", lambda: definitions)
    store = tool_store.get_registry_store()
    with store.writer("tool") as writer:
        for rid, (key, operation) in old.items():
            writer.put("tool", rid, {"resource_id": rid, "resource_type": "tool", "tool_key": "portal:" + key,
                "mount": {"type": "portal", "name": operation}, "title": key, "usage": "", "description": "",
                "version": 3, "created_at": "then"})
        rid = "tool_000000000004"
        writer.put("tool", rid, {"resource_id": rid, "resource_type": "tool", "version": 1, "created_at": "old",
            "title": "paper", "description": "", "usage": "", "mount": {"type": "mcp",
            "connection": {"transport": {"type": "stdio", "command": "/bin/example"}}}})
    settings = {"model": "unchanged", "capability_config": {"skills": [], "tools": [
        {"ref": "tool_000000000002", "enabled": False, "required": False},
        {"ref": "tool_000000000003", "enabled": True, "required": True},
        {"ref": rid, "enabled": True, "capabilities": ["run"]}]}}
    db = _repository(tmp_path).state_store.database
    with db.transaction() as conn:
        if deleted:
            conn.execute("UPDATE residents SET deleted_at=%s WHERE resident_id=%s", ("2026-01-01T00:00:00Z", RESIDENT))
        conn.execute("INSERT INTO resident_execution_configuration(resident_id,execution_settings_json) VALUES(%s,%s)",
                     (RESIDENT, json.dumps(settings)))

    def read_settings():
        with db.read() as conn:
            return json_value(conn.execute("SELECT execution_settings_json FROM resident_execution_configuration "
                                           "WHERE resident_id=%s", (RESIDENT,)).fetchone()[0])
    preview = tool_migration.migrate()
    assert preview == dict(mode="preflight", resource_updates=3, resident_updates=1, retired_tools=2)
    assert read_settings() == settings and store.documents("tool_versions") == {}
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise RuntimeError("retirement interrupted")
        patch.setattr(tool_store, "retire_builtin_tool", fail)
        with pytest.raises(RuntimeError, match="interrupted"):
            tool_migration.migrate(apply=True)
    assert read_settings() == settings and store.documents("tool_versions") == {}
    assert tool_migration.migrate(apply=True) == dict(preview, mode="apply")
    assert tool_store.get_tool_by_key("builtin:hatg_instruction")["resource_id"] == "tool_000000000001"
    module = tool_store.get_tool_by_key("builtin:pulse")
    assert read_settings() == {**settings, "capability_config": {"skills": [], "tools": [
        {"ref": module["resource_id"], "capabilities": ["GetPulse", "PublishPulseItem"], "enabled": True, "required": True},
        {"ref": rid, "enabled": True}]}}
    assert tool_store.get_tool(rid)["name"] == "tool000000000004"
    assert {r["actor"] for r in store.documents("tool_versions").values()} == {"system:migration"}
    assert {r.get("tool_key") for r in tool_store.list_tools()} == {None, "builtin:hatg_instruction", "builtin:pulse"}
    assert tool_migration.migrate(apply=True) == dict(mode="apply", resource_updates=0, resident_updates=0, retired_tools=0)


def test_real_cli_converts_every_installed_legacy_operation(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    _repository(tmp_path)
    registry = tool_store.get_registry_store()
    with registry.writer("tool") as writer:
        for index, (suffix, operation) in enumerate(tool_migration.OLD_OPERATIONS.items(), 1):
            rid = f"tool_{index:012x}"
            writer.put("tool", rid, {"resource_id": rid, "resource_type": "tool", "tool_key": "portal:" + suffix,
                "mount": {"type": "portal", "name": operation}, "title": operation, "description": "",
                "usage": "", "created_at": "then", "version": 1})

    mcp_id = "tool_abcdef012345"
    with registry.writer("tool") as writer:
        writer.put("tool", mcp_id, {"resource_id": mcp_id, "resource_type": "tool", "name": "native",
            "title": "native", "description": "", "usage": "", "created_at": "original", "version": 1,
            "mount": {"type": "mcp", "connection": {"protocol_version": "old", "timeout_seconds": 240,
                "transport": {"type": "stdio", "command": "npx", "env_allowlist": ["PATH"]}}}})

    def cli(mode):
        result = subprocess.run([sys.executable, "-m", "scripts.migrate_builtin_tools", mode],
                                cwd=Path(__file__).resolve().parents[2], text=True, capture_output=True, check=True)
        return json.loads(result.stdout)

    preview = cli("--preflight")
    assert preview["retired_tools"] == len(tool_migration.OLD_OPERATIONS)
    assert registry.documents("tool_versions") == {}
    assert cli("--apply") == dict(preview, mode="apply")
    assert cli("--preflight") == dict(mode="preflight", resource_updates=0, retired_tools=0, resident_updates=0)
    records = tool_store.list_tools()
    assert {r["name"] for r in records} == {"paper", "pulse", "telepus", "hatg_instruction", "native"}
    assert {op for r in records if r["name"] not in {"hatg_instruction", "native"}
            for op in r["capabilities"]} == set(tool_migration.OLD_OPERATIONS.values())

    migrated = tool_store.get_tool(mcp_id)
    assert migrated["mount"]["connection"] == {"tool_timeout_seconds": 240,
        "transport": {"type": "stdio", "command": "npx"}}
    assert migrated["version"] == 2
    assert registry.documents("tool_versions")[mcp_id + ":2"]["actor"] == "system:migration"
