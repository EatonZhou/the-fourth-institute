""":importance: P2

:module: workflow.knowledge
"""
from tests.support.portal_asgi_test_support import post_browser_instruction
from unittest import mock

import pytest

from knowledge_board_lan import knowledge_backend, knowledge_source, knowledge_versions
from management_portal.web import native_knowledge_isa, web_resources
from management_portal.resources.service import ResourceService
from tests.support.permission_test_support import Fact, permissions
from management_portal.resources.errors import ResourceVersionConflict
from management_portal.resources.providers import knowledge
from tests.support.knowledge_versioning_test_support import KNOWLEDGE_ID, _markdown, _frontmatter


@pytest.fixture
def item(tmp_path):
    path = tmp_path / "item.md"
    path.write_text(_markdown().replace("links: {}", "links: {}\ncustom: 'keep me' # comment"))
    record = {"address": KNOWLEDGE_ID, "kb_id": KNOWLEDGE_ID, "type": "thinking",
              "path": str(path), "selected_path": str(path), "selected_file_id": "primary"}
    with mock.patch.object(knowledge_backend, "resolve_item_address", return_value=record), \
            mock.patch("management_portal.resources.content_changes.record_text_change") as history:
        yield path, record, history


@pytest.mark.parametrize("body", ["# New title\n\nNew body\n", "", "---\nversion: 999\n---\nLiteral body"])
def test_provider_body_preserves_metadata_and_records_complete_history(item, body):
    path, record, history = item
    before = path.read_text()
    result = knowledge._update_knowledge(KNOWLEDGE_ID, {"body": body, "expected_version": 3},
                                        actor="resident_0123456789ab")
    after = path.read_text()
    old_meta, new_meta = _frontmatter(before), _frontmatter(after)
    assert {k: v for k, v in old_meta.items() if k != "version"} == {
        k: v for k, v in new_meta.items() if k != "version"}
    assert "custom: 'keep me' # comment" in after
    assert new_meta["version"]["number"] == 4
    assert new_meta["version"]["created_by"] == old_meta["version"]["created_by"]
    assert new_meta["version"]["updated_by"]["agent"] == "resident_0123456789ab"
    match = knowledge_source._FRONT_MATTER_PATTERN.match(after)
    assert after[match.end():] == body
    assert result["resource_id"] == KNOWLEDGE_ID
    assert history.call_args.args[2:4] == (before, after)
    with pytest.raises(ResourceVersionConflict):
        knowledge._update_knowledge(KNOWLEDGE_ID, {"body": "stale", "expected_version": 3})
    assert path.read_text() == after
    assert history.call_count == 1


def test_body_uses_metadata_read_inside_resource_lock(item):
    path, record, _ = item
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    waiting = Event()
    lock = knowledge_backend.knowledge_identity_lock
    def acquiring(identifier):
        waiting.set()
        return lock(identifier)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with lock(KNOWLEDGE_ID), mock.patch.object(knowledge_backend, "knowledge_identity_lock", acquiring):
            editor = pool.submit(knowledge_backend.update_item_text, KNOWLEDGE_ID, body="new body")
            assert waiting.wait(3)
            path.write_text(path.read_text().replace("'keep me'", "'updated before lock'"))
        editor.result(timeout=3)
    assert _frontmatter(path.read_text())["custom"] == "updated before lock"


@pytest.mark.parametrize("payload", [{}, {"body": None}, {"body": 7}, {"body": []},
    {"text": "full", "body": "body"}, {"text": "", "body": ""},
    {"body": "body", "version_recovery_change_ids": []},
    {"body": "body", "address": "thinking_ffffffffffff"}])
def test_invalid_body_update_does_not_write(item, payload):
    path, _, history = item
    before = path.read_bytes()
    with pytest.raises(ValueError):
        knowledge._update_knowledge(KNOWLEDGE_ID, payload)
    assert path.read_bytes() == before
    history.assert_not_called()


@pytest.mark.parametrize("kind", ["companion", "article", "skill", "no_metadata", "invalid_metadata"])
def test_body_rejects_non_knowledge_primary(item, kind):
    path, record, history = item
    if kind == "companion":
        selected = path.with_name("notes.md")
        selected.write_text("companion body")
        record["selected_path"] = str(selected)
    elif kind in {"article", "skill"}:
        record["type"] = kind
    else:
        path.write_text("no metadata" if kind == "no_metadata" else "---\nx: [\n---\nbody")
    before = path.read_bytes()
    with pytest.raises(ValueError):
        knowledge_backend.update_item_text(KNOWLEDGE_ID, body="replacement")
    assert path.read_bytes() == before
    history.assert_not_called()


@pytest.mark.parametrize("prefix", ["\ufeff---\r\nkey: value\r\n---\r\n", "---\nkey: value\n---"])
def test_body_replacement_preserves_frontmatter_format(prefix):
    combined = knowledge_versions.replace_knowledge_body(prefix + ("old" if prefix.endswith("\n") else ""), "new")
    assert combined == prefix + ("" if prefix.endswith("\n") else "\n") + "new"


def test_http_body_and_conflict_use_same_save_owner(item, permissions, monkeypatch):
    path, _, history = item
    actor = "alice"
    payload = {"kb_id": KNOWLEDGE_ID, "body": "updated body", "expected_version": 3}
    permissions.account(actor)
    permissions.place(Fact("thinking", KNOWLEDGE_ID))
    permissions.grant(actor, KNOWLEDGE_ID)
    index = mock.Mock()
    index.get_resource.return_value = {"resource_id": KNOWLEDGE_ID, "resource_type": "thinking"}
    service = ResourceService(index_provider=index)
    knowledge.install_mutation_provider(service)
    monkeypatch.setattr(native_knowledge_isa, "get_resource_service", lambda: service)
    monkeypatch.setattr(web_resources, "get_resource_service", lambda: service)
    notify = mock.Mock()
    monkeypatch.setattr(web_resources, "_notify_resource_index", notify)

    def save(**changes):
        return post_browser_instruction("SaveKnowledgeDetail", {**payload, **changes}, username=actor)

    status, result = save()
    assert status == 200, result
    assert path.read_text().endswith("updated body")
    assert save()[0] == 409
    assert save(body=None)[0] == 400
    assert save(text="both")[0] == 400
    index.project_updated.assert_called_once()
    notify.assert_not_called()
    permissions.deny(actor, KNOWLEDGE_ID, "@contributor")
    assert save(body="denied")[0] == 403
    assert history.call_count == index.project_updated.call_count == 1


@pytest.mark.parametrize("kind", ["article", "experiment"])
def test_detail_text_file_keeps_projected_editor_and_wait(item, permissions, kind):
    path, record, history = item
    root = kind + "_0123456789ab"
    actor = "resident_0123456789ab"
    permissions.place(Fact("resident", actor), Fact(kind, root))
    permissions.grant(actor, root)
    note = path.with_suffix(".txt")
    note.write_text("before")
    record.update(type=kind, kb_id=root, address=root + "/file/note.txt", selected_path=str(note))
    service, notify = ResourceService(index_provider=mock.Mock()), mock.Mock()
    service.update = mock.Mock()
    result = knowledge_backend.save_detail({"kb_id": record["address"], "text": "after"},
                                          actor, service=service, notify_index=notify)
    assert result["kb_id"] == root and note.read_text() == "after"
    assert history.call_args_list[0].args[2:4] == ("before", "after")
    service.update.assert_not_called()
    notify.assert_called_once_with(path=str(note), resource_id=root, kind="updated", wait=True)


def test_detail_projection_failure_reports_committed_save_and_stale_retry(item, permissions):
    from management_portal.resources.errors import ResourceOperationError

    path, _, history = item
    actor = "resident_0123456789ab"
    permissions.place(Fact("resident", actor), Fact("thinking", KNOWLEDGE_ID))
    permissions.grant(actor, KNOWLEDGE_ID)
    index, notify = mock.Mock(), mock.Mock()
    index.project_updated.side_effect = RuntimeError("index unavailable")
    service = ResourceService(index_provider=index)
    knowledge.install_mutation_provider(service)
    payload = {"kb_id": KNOWLEDGE_ID, "body": "committed", "expected_version": 3}
    with pytest.raises(ResourceOperationError) as failure:
        knowledge_backend.save_detail(payload, actor, service=service, notify_index=notify)
    assert failure.value.http_status == 500 and failure.value.details["domain_committed"]
    assert failure.value.details["stage"] == "index_projection"
    with pytest.raises(knowledge_backend.KnowledgeVersionConflict):
        knowledge_backend.save_detail(payload, actor, service=service, notify_index=notify)
    assert path.read_text().endswith("committed")
    assert history.call_count == index.project_updated.call_count == 1
    notify.assert_not_called()
