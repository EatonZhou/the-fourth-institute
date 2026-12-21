"""Release previews use the same registered source as the exported content.

:module: platform.core
"""
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from management_portal.distribution import candidates
from management_portal.distribution.selection import resource_file_scope


@pytest.fixture
def preview(monkeypatch):
    records = {}

    @contextmanager
    def source():
        yield SimpleNamespace(read_index=lambda **filters: {key: record for key, record in records.items()
                              if key in filters.get('resource_ids', records)})

    monkeypatch.setattr(candidates, "read_snapshot", source)
    return records, lambda address: candidates.candidate("read", {"address": address})


@pytest.mark.parametrize("source_path", ["", "other"])
def test_repo_preview_and_export_use_canonical_checkout(tmp_path, preview, source_path):
    records, read = preview
    checkout = tmp_path / "canonical"
    checkout.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (other / "SPEC.md").write_text("wrong checkout")
    for name in ("SPEC.md", "IMPROVE.md"):
        (checkout / name).write_text("## 规范\n", encoding="utf-8")
    identity = "repo_0123456789ab"
    records[identity] = {"resource_type": "repo", "source": {"path": str(other) if source_path else ""},
                         "attributes": {"canonical_checkout": str(checkout), "project_ids": ["demo"]}}
    scope = resource_file_scope(identity, records[identity])
    assert (scope["source"], scope["target"]) == (str(checkout), f"data/projects/demo/codes/{identity}")
    for name in ("SPEC.md", "IMPROVE.md"):
        assert read(f"{identity}/file/{name}") == {"encoding": "utf-8", "content": "## 规范\n"}
    records[identity]["attributes"]["canonical_checkout"] = str(tmp_path / "missing")
    with pytest.raises(ValueError, match="canonical checkout"):
        read(f"{identity}/file/SPEC.md")


@pytest.mark.parametrize("kind, field, folder", [("repo", "canonical_checkout", "codes"), ("article", "canonical_root", "articles")])
def test_repo_and_article_copies_need_an_owning_project_or_an_explicit_location(tmp_path, kind, field, folder):
    root = tmp_path / "content"
    root.mkdir()
    identity = f"{kind}_0123456789ab"
    record = {"resource_type": kind, "source": {}, "attributes": {field: str(root)}}
    with pytest.raises(ValueError, match="no owning project.*file_locations"):
        resource_file_scope(identity, record)
    # The exporter names a location in any exportable area; it must be a canonical reference.
    chosen = resource_file_scope(identity, record, {identity: f"lineages:team/{folder}/{identity}"})
    assert chosen["target"] == f"data/lineages/team/{folder}/{identity}"
    for bad in ("projects:../outside", "projects:/absolute", "provider-state:x", "no-area", "/host/path"):
        with pytest.raises(ValueError):
            resource_file_scope(identity, record, {identity: bad})
    # An owning project places the copy in its own folder; an explicit location still wins.
    record["attributes"]["project_ids"] = ["demo"]
    assert resource_file_scope(identity, record)["target"] == f"data/projects/demo/{folder}/{identity}"
    assert resource_file_scope(identity, record, {identity: f"projects:other/{identity}"})["target"] == f"data/projects/other/{identity}"


def test_registered_source_paths_and_knowledge_body_still_read(tmp_path, preview):
    records, read = preview
    doc = tmp_path / "decision.md"
    doc.write_text("decision body", encoding="utf-8")
    records["decision_0123456789ab"] = {"resource_type": "decision", "source": {"path": str(doc)}}
    assert read("decision_0123456789ab")["content"] == "decision body"
    records["repo_0123456789ab"] = {"resource_type": "repo", "source": {"path": str(tmp_path)}}
    assert read("repo_0123456789ab/file/decision.md")["content"] == "decision body"


@pytest.mark.parametrize("child", ["../outside.md", "/outside.md", "escape.md", ".git/config", ".env"])
def test_repo_preview_retains_file_boundaries(tmp_path, preview, child):
    records, read = preview
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("outside")
    (root / "escape.md").symlink_to(outside)
    (root / ".git").mkdir()
    (root / ".git/config").write_text("private configuration")
    (root / ".env").write_text("private environment")
    records["repo_0123456789ab"] = {"resource_type": "repo", "source": {},
                                   "attributes": {"canonical_checkout": str(root)}}
    with pytest.raises(ValueError, match="escapes the resource"):
        read(f"repo_0123456789ab/file/{child}")


def test_repo_preview_retains_text_size_limit(tmp_path, preview):
    records, read = preview
    (tmp_path / "large.md").write_bytes(b"x" * (4 * 1024 * 1024 + 1))
    records["repo_0123456789ab"] = {"resource_type": "repo", "source": {},
                                   "attributes": {"canonical_checkout": str(tmp_path)}}
    with pytest.raises(ValueError, match="at most 4 MiB"):
        read("repo_0123456789ab/file/large.md")


@pytest.mark.parametrize("kind", ["repo", "article", "decision"])
def test_multiple_projects_require_an_order_independent_explicit_target(tmp_path, kind):
    identity = f"{kind}_0123456789ab"
    path = tmp_path
    if kind == "decision":
        path = tmp_path / "note.md"
        path.write_text("note")
    scopes = []
    for owners in (["A", "B"], ["B", "A"]):
        record = {"resource_type": kind, "attributes": {"project_ids": owners}, "source": {"path": str(path)}}
        with pytest.raises(ValueError, match="multiple owning projects.*file_locations"):
            resource_file_scope(identity, record)
        scopes.append(resource_file_scope(identity, record, {identity: "projects:B/selected"}))
    assert scopes[0] == scopes[1] == {
        "source": str(path), "target": "data/projects/B/selected",
        "knowledge": kind != "repo", "anonymize": kind != "repo",
    }


@pytest.mark.parametrize("kind", ["repo", "article", "paper", "skill", "decision"])
def test_missing_or_redirected_content_cannot_be_selected(tmp_path, kind):
    source = tmp_path / "source"
    record = {"resource_type": kind, "source": {"path": str(source)}, "attributes": {"project_ids": ["A"]}}
    with pytest.raises(ValueError, match="no available"):
        resource_file_scope("selected", record)
    target = tmp_path / "other"
    if kind == "decision":
        target.write_text("other")
    else:
        target.mkdir()
    source.symlink_to(target)
    with pytest.raises(ValueError, match="symlink"):
        resource_file_scope("selected", record)


def test_unapproved_type_and_document_tree_cannot_inherit_an_export_policy(tmp_path):
    doc = tmp_path / "doc.md"
    doc.write_text("example")
    for kind, path in (("novel", doc), ("novel", tmp_path), ("decision", tmp_path)):
        record = {"resource_type": kind, "source": {"path": str(path)}, "attributes": {"project_ids": ["A"]}}
        with pytest.raises(ValueError, match="No file export policy"):
            resource_file_scope("selected", record, {"selected": "projects:A/copy"})


def test_unresolved_repo_has_no_registry_copy_then_uses_exact_bundle_destination(tmp_path):
    from management_portal.distribution.selection import resolve
    from management_portal.distribution.store import digest
    from tests.support.distribution_lineage_options_test_support import ExportSource
    from tests.support.distribution_resource_dependencies_test_support import selected

    source = ExportSource()
    identity = "repo_aaaaaaaaaaaa"
    original = source.read_index()
    record = {"resource_type": "repo", "attributes": {
        "canonical_checkout": str(tmp_path), "project_ids": ["A", "B"],
    }}
    source.read_index = lambda: {**original, identity: record}
    table = ("resource_registry", "repo_records")
    source.tables[table] = SimpleNamespace(columns={})
    source.data[table] = [{"document_id": identity, "document_json": {"id": identity}}]
    snapshot = selected("repo")
    snapshot["resource_types"][0]["instances"] = [identity]
    pending = resolve(snapshot, source)
    assert any(item.get("id") == identity and "file_locations" in item["reason"] for item in pending["unresolved"])
    assert not pending["tables"].get(table)
    location = "projects:B/codes/chosen"
    result = resolve(snapshot, source, resolution={"snapshot_sha256": digest(snapshot),
                                                   "file_locations": {identity: location}})
    assert result["tables"][table][0]["document_json"]["canonical_checkout"] == location
    assert [entry["target"] for entry in result["files"] if entry["source"] == str(tmp_path)] == [
        "data/projects/B/codes/chosen"]


def test_dispatch_explains_explicit_placement_and_binds_the_delivered_text(monkeypatch):
    import hashlib
    from management_portal.distribution import service, team
    from management_portal.society_service.resident import input_scope, protocol

    captured = {}
    monkeypatch.setattr(team, "release_team", lambda: {"facade": "resident_0123456789ab"})
    monkeypatch.setattr(input_scope, "register", lambda **fields: captured.update(fields))
    monkeypatch.setattr(protocol, "deliver_resident_input", lambda request, actor: request["message"])
    message = service.dispatch_run({"actor": "viewer", "run_id": "demo", "mode": "publish", "snapshot": {},
                                    "supervisor_resident_id": "resident_123456789abc", "tau_validation": False})
    prompt = message["content_parts"][0]["text"]
    assert "多个项目" in prompt and "file_locations" in prompt
    assert captured["message_id"] == message["message_id"]
    assert captured["profile"]["input_sha256"] == hashlib.sha256(prompt.encode()).hexdigest()
