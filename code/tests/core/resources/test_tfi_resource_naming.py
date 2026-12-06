"""Field-based reads and strict evidence protocols leave stored data untouched.

:design: decision_15aab18c0ab3


:module: resource.service
"""
from __future__ import annotations

import copy
import hashlib
import json

import pytest

from knowledge_board_lan import knowledge_source
from management_portal.resources import ResourceService
from management_portal.resources.mutation_contracts import ResourceMutationValidationError
from management_portal.permission_system.scheme.compiler import SchemeError, compile_scheme
from management_portal.permission_system.scheme.repository import builtin_documents, source_digest
from management_portal.resources.collaboration_registry import CollaborationDescriptorStore
from management_portal.resources.content_changes import ContentChangeStore


RESIDENT = "resident_0123456789ab"
KNOWLEDGE = "thinking_0123456789ab"
TIME = "2026-10-19T00:00:00Z"


class ReadOnlyRows:
    """Storage boundary: reads return copies; any write is a test failure."""

    def __init__(self, rows):
        from management_portal.resources.registry_store import get_registry_store
        self.database = get_registry_store().database
        self.rows = copy.deepcopy(rows)

    def get(self, collection, resource_id):
        return copy.deepcopy(self.rows.get((collection, resource_id)))

    def writer(self, *args, **kwargs):
        raise AssertionError("a read must not open a registry writer")

    def put(self, *args, **kwargs):
        raise AssertionError("a read must not persist a normalized payload")


def descriptor(schema="archive.collaboration-descriptor.v2"):
    return {"schema": schema, "resource_id": RESIDENT, "title": "Existing name",
            "summary": "", "project_ids": [], "relations": [],
            "attributes": {}, "created_at": TIME, "updated_at": TIME}


def invalid_tags(suffix):
    return [None, 7, True, {}, [], "", f"tfi.{suffix}.v999", f"archive.{suffix}.v999",
            "tfi.unrelated.v2", f"thirdparty.{suffix}.v2", f" tfi.{suffix}.v2"]


@pytest.mark.parametrize("namespace", ["archive", "tfi"])
def test_descriptor_get_accepts_both_tags_without_persisting(namespace):
    """协作描述符按字段读取，两种标签均不写回存储、不改动原载荷。"""
    raw = descriptor(f"{namespace}.collaboration-descriptor.v2")
    registry = ReadOnlyRows({("resident", RESIDENT): raw})
    before = copy.deepcopy(registry.rows)
    store = CollaborationDescriptorStore(registry=registry)
    assert store.get(RESIDENT) == descriptor("tfi.collaboration-descriptor")
    assert registry.rows == before
    assert raw["schema"] == f"{namespace}.collaboration-descriptor.v2"


def test_descriptor_read_ignores_format_labels_but_rejects_invalid_fields():
    store = CollaborationDescriptorStore(registry=ReadOnlyRows({}))
    for tag in invalid_tags("collaboration-descriptor"):
        raw = descriptor(tag)
        before = copy.deepcopy(raw)
        assert store.normalize(raw) == descriptor("tfi.collaboration-descriptor")
        assert raw == before
    for patch in ({"status": "unknown"}, {"attributes": {"owner_service": "forged"}},
                  {"resource_id": KNOWLEDGE}, {"unexpected": True}):
        with pytest.raises(ValueError):
            store.normalize({**descriptor("tfi.collaboration-descriptor"), **patch})


@pytest.mark.parametrize("namespace", ["archive", "tfi"])
def test_descriptor_rejects_deletion_fields_without_writing(namespace):
    registry = ReadOnlyRows({})
    store = CollaborationDescriptorStore(registry=registry)
    raw = {**descriptor(namespace + ".collaboration-descriptor.v2"), "deleted_at": TIME}
    before = copy.deepcopy(raw)
    with pytest.raises(ValueError, match="unsupported"):
        store.normalize(raw)
    assert raw == before
    assert registry.rows == {}


def test_permission_scheme_alias_preserves_rules_and_raw_source_digest():
    """权限方案按实际规则编译；描述标签不影响规则，摘要仍绑定原始内容。

    编译不改动输入；复制来源摘要排除显示身份但包含 schema，所以新旧标签的摘要不同。
    """
    old ={**builtin_documents()["default"], "schema": "archive.permission-scheme.v2"}
    new = {**copy.deepcopy(old), "schema": "tfi.permission-scheme"}
    old_bytes = json.dumps(old, ensure_ascii=False, sort_keys=True)
    new_bytes = json.dumps(new, ensure_ascii=False, sort_keys=True)
    labelled = compile_scheme(old)
    canonical = compile_scheme(new)
    reference = compile_scheme(builtin_documents()["default"])
    for field in ("trees", "patterns", "fixed", "rules", "instructions", "user_categories", "rules_digest"):
        assert getattr(canonical, field) == getattr(reference, field)
        assert getattr(labelled, field) == getattr(reference, field)
    assert dict(canonical.source) == new
    fingerprint = json.dumps({**new, "schema": "tfi.permission-scheme.v2"}, ensure_ascii=False, sort_keys=True)
    assert canonical.digest == hashlib.sha256(fingerprint.encode()).hexdigest()[:16]
    # The copy-source digest excludes display identity, but includes the schema.
    for source in (old, new):
        material = {key: value for key, value in source.items() if key not in ("scheme_id", "title")}
        if material['schema'] == 'tfi.permission-scheme':
            material['schema'] = 'tfi.permission-scheme.v2'
        expected = hashlib.sha256(json.dumps(material, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
        assert source_digest(source) == expected
    assert source_digest(new) != source_digest(old)
    assert json.dumps(old, ensure_ascii=False, sort_keys=True) == old_bytes
    assert json.dumps(new, ensure_ascii=False, sort_keys=True) == new_bytes


def test_permission_scheme_ignores_labels_and_keeps_field_validation():
    old = {**builtin_documents()["default"], "schema": "archive.permission-scheme.v2"}
    for tag in invalid_tags("permission-scheme") + ["tfi.permission-scheme.v1"]:
        raw = {**copy.deepcopy(old), "schema": tag}
        before = copy.deepcopy(raw)
        assert compile_scheme(raw).rules_digest == compile_scheme(old).rules_digest
        assert raw == before
    with pytest.raises(SchemeError) as error:
        compile_scheme({**old, "schema": "tfi.permission-scheme", "trees": {}})
    assert error.value.errors[0]["path"] == "trees"


def recovery_evidence(tmp_path, tag, *, corrupt=False):
    path = tmp_path / "knowledge.md"
    original = f"---\nkb_id: {KNOWLEDGE}\nversion:\n  number: 14\n---\n# Original\n"
    current = "# Current content with lost version\n"
    path.write_text(current)
    def snapshot(text):
        return {"text": text, "sha256": hashlib.sha256(text.encode()).hexdigest(),
                "version": knowledge_source.knowledge_version_record(text)}
    change_id = "1" * 32
    change = {"schema": tag, "change_id": change_id, "actor": RESIDENT, "execution_id": "isolated",
              "resource_id": KNOWLEDGE, "address": KNOWLEDGE, "path": str(path),
              "before": snapshot(original), "after": snapshot(current)}
    if corrupt:
        change["before"]["sha256"] = "0" * 64
    store = ContentChangeStore()
    store.append("isolated", RESIDENT, change)
    return path, original, current, store, [change_id]


def read_change(resource_id, path, ids):
    service = ResourceService()
    changes = service.execution_content_changes("isolated", actor=RESIDENT)
    assert not service.execution_content_changes("isolated", actor="resident_abcdef123456")
    change, = changes
    assert [change["change_id"]] == ids
    assert (change["actor"], change["resource_id"], change["address"], change["path"]) == (
        RESIDENT, resource_id, resource_id, str(path))
    return change


@pytest.mark.parametrize("namespace", ["archive", "tfi"])
def test_recovery_reads_evidence_without_changing_receipt_or_content(tmp_path, namespace):
    path, original, current, store, ids = recovery_evidence(tmp_path, f"{namespace}.resource-content-change.v1")
    retained = store.for_execution("isolated", RESIDENT)
    stamp = path.stat().st_mtime_ns
    change = read_change(KNOWLEDGE, path, ids)
    for side, text in (("before", original), ("after", current)):
        assert change[side]["text"] == text
        assert change[side]["sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert store.for_execution("isolated", RESIDENT) == retained
    assert path.read_text() == current
    assert path.stat().st_mtime_ns == stamp


@pytest.mark.parametrize("tag", ["tfi.resource-content-change.v2", "archive.resource-content-change.v2",
                                 "tfi.unrelated.v1", None, {}, 7])
def test_recovery_ignores_labels_without_changing_evidence(tmp_path, tag):
    path, original, current, store, ids = recovery_evidence(tmp_path, tag)
    retained = store.for_execution("isolated", RESIDENT)
    change = read_change(KNOWLEDGE, path, ids)
    for side, text in (("before", original), ("after", current)):
        assert change[side]["text"] == text
        assert change[side]["sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert store.for_execution("isolated", RESIDENT) == retained
    assert path.read_text() == current




@pytest.mark.parametrize("namespace", ["archive", "tfi"])
def test_recovery_alias_cannot_bypass_snapshot_hash(tmp_path, namespace):
    path, _, current, store, ids = recovery_evidence(tmp_path, f"{namespace}.resource-content-change.v1", corrupt=True)
    retained = store.for_execution("isolated", RESIDENT)
    change = read_change(KNOWLEDGE, path, ids)
    assert change["before"]["sha256"] != hashlib.sha256(change["before"]["text"].encode()).hexdigest()
    # Historical snapshots are readable evidence. Even a correctly labelled
    # receipt cannot authorize a body write or recover a missing version.
    from management_portal.resources.providers import knowledge
    service = ResourceService()
    knowledge.install_mutation_provider(service)
    with pytest.raises(ResourceMutationValidationError) as rejected:
        service.update(KNOWLEDGE, {"text": change["before"]["text"],
                                 "version_recovery_change_ids": ids}, actor=RESIDENT)
    assert rejected.value.commit_state == "not_committed"
    assert any(e["path"] == "/version_recovery_change_ids" for e in rejected.value.details["errors"])
    assert store.for_execution("isolated", RESIDENT) == retained
    assert path.read_text() == current
