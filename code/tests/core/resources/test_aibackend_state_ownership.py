"""Resource registration, permission scope and registry revisions."""

from psycopg import connect
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from tests.support.feature_storage_installation_support import configured, runtime


def test_resource_owner_contributes_its_state_inventory_once():
    from management_portal.features.registry import contributions
    from management_portal.resources.state_declaration import STATE as base
    from management_portal.resources.state_inventory import STATE

    declared = [part for key, part in contributions("state.declarations") if key == "resources"]
    assert declared == [STATE]
    assert set(base.tables) <= set(STATE.tables)


def check_backend_round_trip(configured, source, record_property):
    from dataclasses import replace
    from management_common.runtime_configuration import using_configuration
    from unittest.mock import patch
    from management_portal.resources import runtime as resource_runtime
    from tests.support.runtime_owner_support import reset_registry_store

    with (
        using_configuration(replace(configured, component="resource")),
        patch.object(resource_runtime, "_SERVICES", {}),
    ):
        reset_registry_store()
        try:
            exercise_backend_store(configured, source, record_property)
        finally:
            reset_registry_store()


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
    with registry.database.transaction() as conn:
        dependencies.initialize(conn)
    from management_common.portal.database import _database_schema
    target = f'"{registry.database.schema}".aibackend_records'
    view = f'"{registry.database.schema}".current_resource_documents'
    deps = f'"{_database_schema("directory_lifecycle")}".directory_dependencies'
    original_revision = max(rev for _, rev, _ in source)
    with registry.database.transaction() as conn:
        for rid, rev, doc in source:
            conn.execute(f"INSERT INTO {target} VALUES ('aibackend',%s,%s,%s)", (rid, rev, Jsonb(doc)))
        conn.execute("INSERT INTO registry_collections VALUES ('aibackend',%s)", (original_revision,))
        conn.execute("SELECT setval('registry_revision_seq',%s,true)", (original_revision,))
    assert target.split(".")[-1].strip('"') not in dict(collection_groups(COLLECTIONS))
    for rid, revision, doc in source:
        assert backends.get(rid) == doc
        assert backends.by_key(doc["key"]) == doc
        assert backends.ensure(doc["key"], title="Existing scope must survive") == doc
    assert [doc for _, _, doc in source] == backends.backends()
    assert backends.by_key("account:absent") is None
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
    assert backends.remove(new["key"]) == new["resource_id"]
    assert backends.by_key(new["key"]) is None
    assert backends.remove(new["key"]) == ""
    assert [doc for _, _, doc in source] == backends.backends()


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
    other = "aibackend_1123456789ab"
    source.append((other, 25, {**source[0][2], "resource_id": other, "key": "account:fixture-2"}))
    check_backend_round_trip(configured, source, record_property)
