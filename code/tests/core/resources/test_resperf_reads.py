"""Project statistics, file discovery and bounded previews on actual resource reads.

:module: resource.service
"""
import hashlib
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from management_portal import permission_system
from management_portal.resources import ResourceService, isa
from management_portal.resources import file_references
from management_portal.resources.providers import folder_files
from management_portal.resources.resource_index_records import resource_record
from management_portal.society_service.shared.resource_index_store import IndexStore
from tests.support.workspace_resource_content_test_support import ADDRESS, WORKSPACE, workspace


@pytest.mark.parametrize("entry", ["service", "runtime"])
def test_query_preserves_single_pass_filters_across_index_readiness(monkeypatch, isolated_portal_case, entry):
    from management_portal.resources.index_runtime import ResourceIndexRuntime

    with isolated_portal_case():
        store = IndexStore()
        records = []
        for number, field in enumerate(("match", "type", "project", "status", "facet", "tag")):
            kind = "decision" if field == "type" else "skill"
            records.append(resource_record(
                resource_id=f"{kind}_{number:012x}", resource_type=kind, title=field, adapter="sample",
                facets=["other" if field == "facet" else "wanted"],
                attributes={"project_ids": ["Q" if field == "project" else "P"],
                            "status": "old" if field == "status" else "active",
                            "tag": "blue" if field == "tag" else "red"},
            ))
        store.publish_snapshot("sample", records, {})
        adapter = SimpleNamespace(resource_types={"skill", "decision"})
        runtime = ResourceIndexRuntime(store=store, adapters=[adapter],
                                       adapter_layer_factory=lambda *a, **kw: SimpleNamespace(adapters={"sample": adapter}))
        owner = ResourceService(index_provider=runtime) if entry == "service" else runtime
        monkeypatch.setattr(permission_system, "permitted_ids", lambda actor, instr, param, ids: set(ids))
        result = owner.query(actor="alice", resource_types=iter(["skill"]), projects=iter(["P"]),
                             statuses=iter(["active"]), facets=iter(["wanted"]), attribute_filters={"tag": iter(["red"])})
        assert [item["title"] for item in result["resources"]] == ["match"]
        assert result["total"] == 1


def test_empty_project_changes_skip_unavailable_index():
    service = ResourceService(index_provider=None)
    assert service.project_changes(iter(["", " "]), actor="alice") == {}


@pytest.mark.parametrize("content,binary,text", [
    (b"ok\xffMORE", True, ""),
    (b"ok\xe2!MORE", True, ""),
    ("ok中文".encode(), False, "ok"),
])
def test_preview_only_drops_incomplete_utf8_at_the_limit(workspace, monkeypatch, content, binary, text):
    monkeypatch.setattr(isa, "_service", lambda: workspace.service)
    workspace.file.write_bytes(content)
    args = {"address": ADDRESS, "preview": True, "max_bytes": 4}
    result = isa.read_resource(SimpleNamespace(caller="alice", argument=args.get))
    assert (result["binary"], result["text"]) == (binary, text)
    assert result["truncated"] and "version" not in result


@pytest.mark.parametrize("initial,after,limit", [
    (b"ab", b"abcdef", 4), (b"ab", b"abcdef", 16),
    (b"", b"abcdef", 4), (b"ab", b"", 4), (b"", b"", 4),
])
def test_preview_uses_file_size_at_range_read_even_when_mtime_is_preserved(workspace, monkeypatch, initial, after, limit):
    monkeypatch.setattr(isa, "_service", lambda: workspace.service)
    workspace.file.write_bytes(initial)
    original = folder_files.read_content_range

    def resize(resolved, root, *, start, end):
        workspace.file.write_bytes(after)
        stamp = resolved["content_mtime_ns"]
        os.utime(workspace.file, ns=(stamp, stamp))
        return original(resolved, root, start=start, end=end)

    monkeypatch.setattr(folder_files, "read_content_range", resize)
    args = {"address": ADDRESS, "preview": True, "max_bytes": limit}
    result = isa.read_resource(SimpleNamespace(caller="alice", argument=args.get))
    assert (result["text"], result["size"], result["truncated"]) == (after[:limit].decode(), len(after), limit < len(after))
    assert result.get("version") == (None if limit < len(after) else hashlib.sha256(after).hexdigest())


def test_workspace_conflict_hashes_large_current_file_in_bounded_reads(workspace, monkeypatch):
    from management_portal.hatg.contracts import InstructionError

    monkeypatch.setattr(isa, "_service", lambda: workspace.service)
    data = b"abc" * 500000
    workspace.file.write_bytes(data)
    fdopen = os.fdopen

    def bounded(fd, mode="r", *args, **kwargs):
        stream = fdopen(fd, mode, *args, **kwargs)
        if mode == "rb" and os.fstat(fd).st_size == len(data):
            read = stream.read

            def read_chunk(size=-1):
                assert 0 < size < len(data)
                return read(size)

            stream.read = read_chunk
        return stream

    monkeypatch.setattr(os, "fdopen", bounded)
    args = {"address": ADDRESS, "content": "late"}
    with pytest.raises(InstructionError) as error:
        isa.update_workspace_file(SimpleNamespace(caller="alice", argument=args.get, expected_version="stale"))
    assert error.value.code == "instruction.version_conflict"
    assert error.value.details["current_version"] == hashlib.sha256(data).hexdigest()
    assert workspace.file.read_bytes() == data


def test_project_counts_skip_team_descriptors_and_recheck_resource_access(monkeypatch, isolated_portal_case):
    with isolated_portal_case():
        store = IndexStore()
        members = [f"resident_{i:012x}" for i in range(512)]
        skills = [f"skill_{i:012x}" for i in range(25)]
        store.publish_snapshot("sample", [
            resource_record(resource_id=rid, resource_type=rid.split("_")[0], title=rid, adapter="sample",
                            attributes={"project_ids": ["P", "Q"]}, modified_at="2026-05-01")
            for rid in [*members, *skills]
        ], {})
        projected = []

        def descriptors(records):
            projected.extend(r["resource_id"] for r in records)
            return {rid: {"project_ids": ["P"]} for rid in projected}

        service = ResourceService(index_provider=store,
                                  collaboration_store=SimpleNamespace(attributes_for_records=descriptors))
        allowed = set(skills[1:])

        def readable(actor, instruction, parameter, ids):
            assert actor == "alice"
            return allowed.intersection(ids)

        monkeypatch.setattr(permission_system, "permitted_ids", readable)
        monkeypatch.setattr(isa, "_service", lambda: service)
        monkeypatch.setattr(isa, "_project_record", lambda rid, actor: {"resource_id": rid})
        inv = SimpleNamespace(caller="alice", argument={"project_id": "P", "view": "resources"}.get)
        result = isa.get_project(inv)
        assert result["resource_counts"] == {"skill": 24}
        assert result["single_resource_urls"] == {}
        assert [r["resource_id"] for r in result["recent_changes"]] == skills[1:21]
        assert len(projected) == 0
        allowed.intersection_update([skills[-1]])
        assert isa.get_project(inv)["single_resource_urls"] == {"skill": f"/resource/skill?item={skills[-1]}"}
        allowed.clear()
        assert isa.get_project(inv) == {"resource_counts": {}, "single_resource_urls": {}, "recent_changes": []}


@pytest.mark.parametrize("operation", ["directory", "preview", "exact_search"])
def test_workspace_read_resolves_one_current_descriptor_per_operation(workspace, monkeypatch, operation):
    service = workspace.service
    monkeypatch.setattr(isa, "_service", lambda: service)
    lookup = Mock(wraps=service._collaboration.get)
    monkeypatch.setattr(service._collaboration, "get", lookup)

    def run():
        if operation == "exact_search":
            return service.query(q=ADDRESS, actor="alice")["resources"][0]["title"]
        directory = operation == "directory"
        args = {"address": WORKSPACE + "/file/sample" if directory else ADDRESS, "preview": True, "max_bytes": 4}
        result = isa.read_resource(SimpleNamespace(caller="alice", argument=args.get))
        if directory:
            return result["entries"][0]["name"]
        assert result["truncated"] and "version" not in result
        assert result["allows"]["UpdateWorkspaceFile"]
        return result["text"]

    assert run() == {"preview": "# Ve", "exact_search": workspace.file.name, "directory": "plans"}[operation]
    assert lookup.call_count == 1
    del workspace.grants["alice", WORKSPACE]
    with pytest.raises(PermissionError):
        run()
    assert lookup.call_count == 2


def test_large_directory_filters_names_before_paging_without_reparsing_ordinary_paths(tmp_path, monkeypatch):
    root = tmp_path / "listing"
    root.mkdir()
    for i in range(600):
        (root / f"file{i:04}.md").touch()
    for name in (".cache", "PRIVATE_KEYS", "aUTh", "secrets", "Node_Modules", "credentials", "__pycache__"):
        (root / name).mkdir()
    (root / "Z").mkdir()
    windows_path = Mock(wraps=file_references.PureWindowsPath)
    monkeypatch.setattr(file_references, "PureWindowsPath", windows_path)
    with folder_files.open_target(root, ()) as (fd, info):
        first = folder_files._listing(fd, "resident_0123456789ab", (), limit=2, binding=info)
    assert first["hidden_count"] == 7 and first["truncated"]
    assert [row["name"] for row in first["entries"]] == ["Z", "file0000.md"]
    assert windows_path.call_count == 0
    for bad in ("C:relative", "z:/absolute", r"\\server\share\file", "//server/share/file", "../secrets"):
        with pytest.raises(ValueError):
            file_references.portable_parts(bad)


def test_indexed_references_share_one_root_and_recheck_the_next_request(monkeypatch):
    from contextvars import copy_context
    from management_portal.resources.providers import indexed
    from management_portal.resources.index_runtime import ResourceIndexRuntime

    ids = ["skill_123456789abc", "skill_123456789def"]
    store = IndexStore()
    store.publish_snapshot("sample", [
        resource_record(resource_id=rid, resource_type="skill", title=rid, adapter="sample",
                        attributes={"version": 2}) for rid in ids
    ], {})
    adapter = SimpleNamespace(resource_types={"skill"})
    runtime = ResourceIndexRuntime(store=store, adapters=[adapter],
                                   adapter_layer_factory=lambda *args, **kwargs: SimpleNamespace(adapters={"sample": adapter}))
    service = ResourceService(index_provider=runtime)
    indexed.install_resolver(service)
    granted = set(ids)
    decisions = []
    contexts = []

    def permit(actor, instruction, parameter, identifiers):
        assert (instruction, parameter) == ("ResolveResource", "address")
        decisions.append((actor, set(identifiers)))
        contexts.append(copy_context())
        return granted.intersection(identifiers) if actor == "alice" else set()

    lookup = Mock(wraps=store.get)
    monkeypatch.setattr(store, "get", lookup)
    monkeypatch.setattr(permission_system, "permitted_ids", permit)
    result = service.query(actor="alice", q=ids[0])
    assert result["total"] == 1 and result["resources"][0]["resource_id"] == ids[0]
    assert lookup.call_count == 1
    assert decisions == [("alice", {ids[0]})]
    decisions.clear()
    lookup.reset_mock()
    assert [r["status"] for r in service.references([*ids, ids[0]], actor="alice")["items"]] == ["available"] * 3
    assert lookup.call_count == 2 and decisions == [("alice", set(ids))]
    granted.remove(ids[0])
    assert service.query(actor="alice", q=ids[0])["total"] == 0
    with pytest.raises(KeyError):
        contexts[0].run(service.reference, ids[0], actor="alice")
    with pytest.raises(KeyError):
        service.reference(ids[1], actor="bob")
    assert service.reference(ids[1], actor="alice")["title"] == ids[1]
