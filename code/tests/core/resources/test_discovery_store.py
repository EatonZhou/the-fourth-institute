"""Resource discovery storage ownership and explicit historical installation.

:module: resource.service
"""

import pytest
from management_portal.resources import discovery_store
from management_portal.resources.registry_store import (
    RegistryStore,
    initialize_current_owner_tables,
)
from tests.support.directory_fixture_support import directory_owners  # noqa: F401


@pytest.mark.usefixtures("directory_owners")
def test_owned_descriptors_preserve_original_values_and_view_composition():
    store = RegistryStore()
    db = store.database
    documents = {
        kind: {
            "resource_id": kind + "_012345abcdef",
            "schema": "historic-label",
            "attributes": {"future": [None, True, {"x": 3}]},
            "future_top_level": "retain raw",
        }
        for kind in discovery_store.KINDS
    }
    with store.writer(*discovery_store.KINDS, "repo", "paper", "knowledge") as writer:
        for kind, doc in documents.items():
            writer.put(kind, doc["resource_id"], doc)
        writer.put("repo", "repo_keep", {"id": "repo_keep", "checkouts": []})
        for kind in ("paper", "knowledge"):
            writer.put(kind, kind + "_keep", {"id": kind + "_keep"})
    with db.transaction() as c:
        initialize_current_owner_tables(c, db.schema)
    store = RegistryStore()
    for kind, doc in documents.items():
        assert store.get(kind, doc["resource_id"]) == doc
    assert store.get("repo", "repo_keep")["checkouts"] == []
    assert store.get("paper", "paper_keep") == {"id": "paper_keep"}
    with db.read() as c:
        assert (
            c.execute("SELECT count(*) FROM discovery_descriptors").fetchone()[0] == 3
        )
        assert not c.execute(
            "SELECT 1 FROM registry_documents WHERE collection=ANY(%s)",
            (list(discovery_store.KINDS),),
        ).fetchone()


@pytest.mark.isolated_storage_shape
@pytest.mark.usefixtures("directory_owners")
def test_runtime_install_refuses_untransferred_history_and_offline_install_preserves_it():
    from scripts.tfi_release_initialization import initialize_directory_dependencies

    store = RegistryStore()
    db = store.database
    doc = {
        "resource_id": "resident_abcdef012345",
        "attributes": {"opaque": "keep"},
        "schema": "historic",
    }
    from psycopg.types.json import Jsonb

    with db.transaction() as c:
        c.execute(
            "INSERT INTO registry_documents VALUES(%s,%s,%s,%s)",
            ("resident", doc["resource_id"], 7, Jsonb(doc)),
        )
        c.execute(
            "INSERT INTO registry_collections VALUES('resident',7) ON CONFLICT(collection) DO UPDATE SET revision=7"
        )
    with pytest.raises(RuntimeError, match="owner transfer"):
        RegistryStore().install()
    with db.transaction() as c:
        # The formal offline initializer includes all already-published owners.
        initialize_directory_dependencies(c.raw)
    assert RegistryStore().get("resident", doc["resource_id"]) == doc
    with db.read() as c:
        assert (
            c.execute(
                "SELECT revision FROM discovery_descriptors WHERE document_id=%s",
                (doc["resource_id"],),
            ).fetchone()[0]
            == 7
        )
    with db.transaction() as c:
        assert discovery_store.import_restored(c, db.schema) == 0
        c.execute(
            "INSERT INTO registry_documents VALUES(%s,%s,%s,%s)",
            ("resident", doc["resource_id"], 8, Jsonb(doc)),
        )
    with pytest.raises(ValueError, match="authorities disagree"):
        with db.transaction() as c:
            discovery_store.import_restored(c, db.schema)
    with db.read() as c:
        assert (
            c.execute(
                "SELECT revision FROM registry_documents WHERE collection='resident'"
            ).fetchone()[0]
            == 8
        )
        assert (
            c.execute(
                "SELECT revision FROM discovery_descriptors WHERE collection='resident'"
            ).fetchone()[0]
            == 7
        )


@pytest.mark.parametrize("kind", discovery_store.KINDS)
def test_optional_seed_removes_discovery_ownership_and_retains_platform(kind):
    import json
    from scripts.tfi_seed_selection import LENIA_PROJECT, inserts, selection

    def row(identity, project):
        document = json.dumps(
            {
                "resource_id": identity,
                "project_ids": [project],
                "attributes": {"opaque": {"keep": True}},
            }
        )
        return (
            f'INSERT INTO "resource_registry"."discovery_descriptors" '
            f'("collection","document_id","revision","document_json") '
            f"VALUES ('{kind}','{identity}',4,'{document}'::jsonb);\n"
        )

    retained = row(kind + "_keep", "AI员工")
    original = row(kind + "_case", LENIA_PROJECT) + retained
    selected, removed, paths = selection(
        original, {"files": {"projects": "data/projects"}}
    )
    assert selected.strip() == retained.strip()
    assert [r[3]["document_id"] for r in inserts(selected)] == [kind + "_keep"]
    assert kind + "_case" in removed and kind + "_keep" not in removed
    assert paths == {"data/projects/" + LENIA_PROJECT}


@pytest.mark.usefixtures("directory_owners")
def test_descriptor_edit_invalidates_cache_but_readonly_preview_keeps_committed_snapshot(
    monkeypatch,
):
    from management_portal.resources.collaboration_registry import (
        CollaborationDescriptorStore,
    )

    registry = RegistryStore()
    descriptor = {
        "resource_id": "resident_123456abcdef",
        "title": "before",
        "status": "active",
        "project_ids": [],
        "relations": [],
        "attributes": {"extension": {"keep": [None, True]}},
    }
    descriptors = CollaborationDescriptorStore(registry=registry)
    descriptors.put(descriptor)
    assert descriptors.get(descriptor["resource_id"])["title"] == "before"
    before = registry.readonly_snapshot("resident")

    def forbidden(*args, **kwargs):
        raise AssertionError("Read must not install or migrate storage")

    monkeypatch.setattr(registry, "install", forbidden)
    monkeypatch.setattr(registry.database, "install_schema", forbidden)
    with registry.writer("resident") as writer:
        changed = writer.get("resident", descriptor["resource_id"])
        changed["title"] = "after"
        writer.put("resident", descriptor["resource_id"], changed)
        assert registry.readonly_snapshot("resident") == before
    current = descriptors.get(descriptor["resource_id"])
    assert current["title"] == "after"
    assert current["attributes"] == descriptor["attributes"]
    after = registry.readonly_snapshot("resident")
    assert (
        after[0] > before[0] and after[1][descriptor["resource_id"]]["title"] == "after"
    )
