"""Published template installation and restore use the isolated PostgreSQL owner.

:module: platform.core
"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest
from psycopg.errors import UndefinedTable

from management_portal.society_service import templates
from management_portal.society_service.templates import builtins, kinds, marketplace, store
from management_portal.society_service.templates.registry import TemplateError


def declarations():
    return [{"builtin_key": f"published_{n}", "template_id": f"template_{n:012x}",
             "kind": "prompt", "title": f"Published {n}", "body": {"message": "published"}}
            for n in range(1, 4)]


def snapshot():
    with store.database().read() as connection:
        return {table: sorted(store.read_rows(connection, table), key=repr) for table in
                ("templates", "installed_builtins", "builtin_template_sources")}


def reject_dirty():
    raise AssertionError("ordinary operation evaluated unpublished definitions")


def test_empty_reads_and_ordinary_writes_never_install(monkeypatch):
    monkeypatch.setattr(builtins, "definitions", reject_dirty)
    assert templates.list_templates() == []
    with pytest.raises(KeyError):
        templates.get("template_000000000001")
    with pytest.raises(TemplateError, match="已发布安装"):
        templates.restore("template_000000000001", "author")
    monkeypatch.setattr(marketplace, "is_admin", lambda actor: False)
    item = templates.create({"kind": "prompt", "title": "Mine", "body": {"message": "hello"}}, "author")
    identity = item["template_id"]
    templates.update(identity, {"title": "My edit"}, "author")
    assert marketplace.publish(identity, "author")["item"]["title"] == "My edit"
    templates.delete(identity)
    assert snapshot() == {"templates": [], "installed_builtins": [], "builtin_template_sources": []}


def test_explicit_install_updates_only_untouched_and_restore_uses_published_source(monkeypatch):
    published = declarations()
    result = store.install_builtins(published)
    assert result == {item["builtin_key"]: item["template_id"] for item in published}
    first = snapshot()
    assert store.install_builtins(deepcopy(published)) == result
    assert snapshot() == first
    edited, deleted, untouched = (item["template_id"] for item in published)
    templates.update(edited, {"title": "My edit"}, "author")
    templates.delete(deleted)
    local_edit = store.get(edited)
    updated = deepcopy(published)
    for item in updated:
        item["title"] += " v2"
    monkeypatch.setattr(builtins, "definitions", reject_dirty)
    before = snapshot()
    # List/get are real reads and cannot refresh stored metadata or source snapshots.
    assert len(templates.list_templates()) == 2
    assert templates.get(edited)["title"] == "My edit"
    assert snapshot() == before
    store.install_builtins(updated)
    assert store.get(edited) == local_edit
    with pytest.raises(KeyError):
        store.get(deleted)
    assert store.get(untouched)["title"].endswith("v2")
    assert store.get(untouched)["version"] == 2
    second = snapshot()
    store.install_builtins(updated)
    assert snapshot() == second
    for identity in (deleted, edited):
        restored = templates.restore(identity, "author")
        assert restored["title"].endswith("v2")
        assert restored["builtin_key"] == result_key(result, identity)
        assert restored["builtin_source"] == store.content_hash(restored)
    # Removing a declaration retains its identity and last published restore source.
    store.install_builtins([])
    templates.delete(deleted)
    assert templates.restore(deleted, "author")["title"].endswith("v2")


def result_key(result, identity):
    return next(key for key, value in result.items() if value == identity)


@pytest.mark.parametrize("already_installed", [False, True])
def test_failure_rolls_back_sources_ledger_and_content_then_retries(monkeypatch, already_installed):
    source = declarations()
    if already_installed:
        store.install_builtins(source)
        for item in source:
            item["description"] = "new publication"
    before = snapshot()
    original = store._write
    def fail(connection, rows):
        original(connection, rows)
        raise RuntimeError("failed after template writes")
    with monkeypatch.context() as patch:
        patch.setattr(store, "_write", fail)
        with pytest.raises(RuntimeError, match="after template writes"):
            store.install_builtins(source)
    assert snapshot() == before
    store.install_builtins(source)
    assert all(row["version"] == (2 if already_installed else 1) for row in store.all_templates())
    after = snapshot()
    store.install_builtins(source)
    assert snapshot() == after


def test_legacy_ledger_adopts_published_sources_without_resurrecting_or_overwriting():
    source = declarations()
    store.install_builtins(source)
    edited, deleted = (item["template_id"] for item in source[:2])
    templates.update(edited, {"title": "Existing edit"}, "author")
    templates.delete(deleted)
    with store.database().transaction("templates") as connection:
        connection.execute("DELETE FROM builtin_template_sources")
    for item in source:
        item["title"] += " new release"
    store.install_builtins(source)
    assert store.get(edited)["title"] == "Existing edit"
    with pytest.raises(KeyError):
        store.get(deleted)
    assert templates.restore(deleted, "author")["title"].endswith("new release")


def test_schema_installation_is_explicit_and_read_paths_do_not_create_source_table():
    with store.database().transaction("templates") as connection:
        connection.execute("DROP TABLE builtin_template_sources")
    try:
        assert store.all_templates() == []
        with pytest.raises(UndefinedTable):
            store.install_builtins(declarations())
        with store.database().read() as connection:
            assert connection.execute("SELECT to_regclass('builtin_template_sources') AS name").fetchone()["name"] is None
            assert store.read_rows(connection, "installed_builtins") == []
    finally:
        store.database().install()
    assert store.install_builtins(declarations())


def test_parallel_installers_share_owner_lock_and_keep_one_version():
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(store.install_builtins, declarations()) for _ in range(2)]
        assert futures[0].result(timeout=20) == futures[1].result(timeout=20)
    assert len(store.all_templates()) == 3
    assert all(row["version"] == 1 for row in store.all_templates())


@pytest.mark.parametrize("mutation", ["duplicate_key", "duplicate_id", "invalid", "changed_identity", "custom_collision"])
def test_invalid_publication_never_changes_owner_state(mutation):
    source = declarations()
    if mutation == "duplicate_key":
        source[1]["builtin_key"] = source[0]["builtin_key"]
    elif mutation == "duplicate_id":
        source[1]["template_id"] = source[0]["template_id"]
    elif mutation == "invalid":
        source[-1]["kind"] = "missing-kind"
    elif mutation == "changed_identity":
        store.install_builtins(source)
        source[-1]["template_id"] = "template_ffffffffffff"
    else:
        custom = store.save(kinds.normalize({"kind": "prompt", "title": "Custom", "body": {"message": "hello"}}), "author")
        source[-1]["template_id"] = custom["template_id"]
    before = snapshot()
    with pytest.raises(TemplateError):
        store.install_builtins(source)
    assert snapshot() == before
