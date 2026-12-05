"""Resource registration, permission-scope writes and directory fences after cutover."""

from psycopg import connect
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest

from scripts.migrations import state_cutover_resource as migration
from tests.support.feature_storage_installation_support import configured, runtime


def test_project_resources_contribution_is_package_local():
    from management_portal.features import registry as features
    from management_portal.features.project_resources.declaration import STATE
    from management_portal.features.registry import contributions
    from management_portal.resources.state_declaration import STATE as resource_state

    assert STATE is resource_state
    feature = next(f for f in features.FEATURES if f.key == "project_resources")
    prefix = "management_portal.features.project_resources."
    assert all(target.startswith(prefix) for target in feature.contributions.values())
    declarations = [
        part
        for _, part in contributions("state.declarations")
        if part.owner == STATE.owner
    ]
    assert len(declarations) == 1
    assert set(STATE.tables) <= set(declarations[0].tables)


def check_backend_round_trip(configured, source, record_property):
    from dataclasses import replace
    from management_common.runtime_configuration import using_configuration
    from unittest.mock import patch
    from management_portal.resources import runtime as resource_runtime
    from management_portal.resources.registry_store import (
        reset_registry_store_for_tests,
    )

    with (
        using_configuration(replace(configured, component="resource")),
        patch.object(resource_runtime, "_SERVICE", None),
    ):
        reset_registry_store_for_tests()
        try:
            exercise_backend_store(configured, source, record_property)
        finally:
            reset_registry_store_for_tests()


def exercise_backend_store(configured, source, record_property):
    from management_portal.resources import aibackend_store as backends
    from management_portal.resources.registry_store import (
        get_registry_store,
        collection_groups,
    )
    from management_portal.resources.registry_directory_records import COLLECTIONS
    from management_portal import permission_system
    from management_portal.permission_system.scheme.repository import builtin_documents

    from management_common.directory import dependencies

    registry = get_registry_store()
    registry.install()
    permission_system.install_storage()
    permission_system.install_published_builtins(builtin_documents())
    generic = migration.rel("resource_registry", "registry_documents")
    target = migration.rel("resource_registry", "aibackend_records")
    view = migration.rel("resource_registry", "current_resource_documents")
    with registry.database.transaction() as connection:
        dependencies.initialize(connection)
    dirty = migration.rel("directory_lifecycle", "directory_dependency_dirty")
    deps = migration.rel("directory_lifecycle", "directory_dependencies")
    with connect(configured.database_url, row_factory=dict_row) as conn:
        conn.execute(
            f"CREATE TABLE {generic} (collection text, document_id text, revision bigint, document_json jsonb)"
        )
        conn.execute(
            f"CREATE OR REPLACE VIEW {view} AS SELECT * FROM {generic} UNION ALL SELECT collection,document_id,revision,document_json FROM {target}"
        )
        with conn.cursor() as cur:
            cur.executemany(
                f"INSERT INTO {generic} VALUES ('aibackend',%s,%s,%s)",
                [(rid, rev, Jsonb(doc)) for rid, rev, doc in source],
            )
        collection_table = migration.rel("resource_registry", "registry_collections")
        sequence = migration.rel("resource_registry", "registry_revision_seq")
        original_revision = max(rev for _, rev, _ in source)
        conn.execute(
            f"INSERT INTO {collection_table} VALUES ('aibackend', %s)",
            (original_revision,),
        )
        conn.execute(
            "SELECT setval(%s::regclass,%s,true)", (sequence, original_revision)
        )
        with (
            pytest.raises(ValueError, match="directory dependency"),
            conn.transaction(),
        ):
            conn.execute(
                f"INSERT INTO {dirty} VALUES ('resource',%s)",
                ("aibackend:" + source[0][0],),
            )
            migration.migrate(conn)
        assert conn.execute(f"SELECT count(*) AS n FROM {generic}").fetchone()[
            "n"
        ] == len(source)
        for _ in range(2):
            migration.migrate(conn)
            migration.verify(conn)
        expected = [(rid, rev, doc) for rid, rev, doc in source]
        for relation in (target, view):
            rows = conn.execute(
                f"SELECT document_id,revision,document_json FROM {relation} WHERE collection='aibackend' ORDER BY document_id"
            )
            assert [tuple(row.values()) for row in rows] == expected
    assert target.split(".")[-1].strip('"') not in dict(collection_groups(COLLECTIONS))
    for rid, revision, doc in source:
        assert backends.get(rid) == doc
        assert backends.by_key(doc["key"]) == doc
        assert backends.ensure(doc["key"], title="Existing scope must survive") == doc
    assert [doc for _, _, doc in source] == backends.backends()
    record_property("verified_original_records", len(source))
    new = backends.ensure("api:cutover-isolated", title="Isolated backend", grantees=[])
    granted = backends.set_grantees(new["resource_id"], [backends.EVERYONE])
    assert (
        granted["grantees"] == [backends.EVERYONE]
        and granted["version"] == new["version"] + 1
    )
    assert backends.get(new["resource_id"]) == granted
    with connect(configured.database_url, row_factory=dict_row) as conn:
        read = conn.execute(
            f"SELECT document_json,revision FROM {view} WHERE collection='aibackend' AND document_id=%s",
            (new["resource_id"],),
        ).fetchone()
        assert read["document_json"] == granted
        assert read["revision"] == registry.revision("aibackend") > original_revision
        assert (
            conn.execute(
                f"SELECT count(*) AS n FROM {deps} WHERE kind='resource' AND starts_with(object_id,'aibackend:')"
            ).fetchone()["n"]
            == 0
        )
        for rid, rev, doc in source:
            assert conn.execute(
                f"SELECT revision,document_json FROM {target} WHERE document_id=%s",
                (rid,),
            ).fetchone() == {"revision": rev, "document_json": doc}


def test_backend_store_preserves_scope_and_revisions(configured, record_property):
    rid = "aibackend_0123456789ab"
    source = [
        (
            rid,
            24,
            {
                "resource_id": rid,
                "resource_type": "aibackend",
                "key": "account:fixture",
                "title": "Account",
                "version": 3,
                "grantees": ["resident_123456abcdef"],
            },
        )
    ]
    check_backend_round_trip(configured, source, record_property)
