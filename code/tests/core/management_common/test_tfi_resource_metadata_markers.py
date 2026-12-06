"""Resource metadata labels do not gate reads or rewrite existing rows.

:design: decision_15aab18c0ab3


:module: resource.service
"""
from __future__ import annotations

import uuid

import pytest

from management_common.portal.database import portal_database
from management_portal.workbench.integration import resource_index_backend as index
from management_portal.society_service.shared import resource_index_store
from management_portal.resources import registry_store as registry
from tests.support.resource_index_backend_test_support import _record


@pytest.fixture(params=["registry", "index"])
def marker_store(request, monkeypatch):
    kind = request.param
    schema = "marker_" + uuid.uuid4().hex[:10]
    database = portal_database(schema=schema)
    if kind == "registry":
        monkeypatch.setattr(registry, "portal_database", lambda **kwargs: database)

        registry.RegistryStore().install()
        reopen = registry.RegistryStore

        table, suffix = "registry_meta", "resource-registry.v2"
        rows_table = registry.collection_table("aibackend")
    else:
        monkeypatch.setattr(resource_index_store, "resource_database_schema", lambda: schema)
        resource_index_store.install_index_schema()
        reopen = index.IndexStore
        table, suffix = "resource_index_meta", "resource-index-store.v1"
        rows_table = "resource_index_records"
    return kind, database, reopen, table, suffix, rows_table


def snapshot(database, table):
    with database.snapshot() as connection:
        return [dict(row) for row in connection.execute(
            f"SELECT xmin::text AS row_version, * FROM {table} ORDER BY 2"
        ).fetchall()]


def marker(database, table):
    return next(row for row in snapshot(database, table) if row["key"] == "schema")


def create_historical_marker(database, table, value):
    with database.transaction() as connection:
        connection.execute(f"CREATE TABLE {table}(key text PRIMARY KEY,value text NOT NULL)")
        connection.execute(f"INSERT INTO {table} VALUES ('schema',%s)", (value,))


def test_new_store_writes_tfi_marker_and_reopen_is_read_only(marker_store):
    _, database, reopen, table, _, rows = marker_store
    for _ in range(2):
        reopen()
        with database.snapshot() as connection:
            assert connection.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0] is None
            assert connection.execute("SELECT to_regclass(%s)", (rows,)).fetchone()[0] is not None


@pytest.mark.parametrize("namespace", ["archive", "tfi"])
def test_existing_marker_and_documents_keep_value_and_xmin(marker_store, namespace):
    """资源注册与索引按实际表结构读取，历史标签和事务版本均不改写。"""
    kind, database, reopen, table, suffix, rows = marker_store
    store = reopen()
    if kind == "registry":
        with database.transaction() as connection:
            connection.execute(
                f"INSERT INTO {rows}(collection,document_id,revision,document_json) VALUES ('aibackend', 'original', 17, %s)",
                ('{"schema":"archive.fixture.v1","value":"unchanged"}',),
            )
    else:
        store.publish_snapshot("skill", [_record("skill_0123456789ab", "skill", adapter="skill")], {})
    create_historical_marker(database, table, namespace + "." + suffix)
    before_marker, before_rows = marker(database, table), snapshot(database, rows)
    reopened = reopen()
    assert marker(database, table) == before_marker
    assert snapshot(database, rows) == before_rows
    if kind == "index":
        assert reopened.internal_get("skill_0123456789ab")["resource_id"] == "skill_0123456789ab"
    else:
        assert reopened.get("aibackend", "original") == {"schema": "archive.fixture.v1", "value": "unchanged"}
    reopen()
    assert marker(database, table) == before_marker
    assert snapshot(database, rows) == before_rows


@pytest.mark.parametrize("value", [
    "tfi.resource-registry.v1", "archive.resource-registry.v3",
    "tfi.resource-index-store.v2", "archive.resource-index-store.v0",
    "foreign.resource-index-store.v1", " tfi.resource-registry", "7", "",
])
def test_marker_name_version_or_prefix_does_not_gate_reads_or_rewrite(marker_store, value):
    kind, database, reopen, table, _suffix, rows = marker_store
    store = reopen()
    if kind == "registry":
        with store.writer("aibackend") as writer:
            writer.put("aibackend", "original", {"value": "unchanged"})
    else:
        store.publish_snapshot("skill", [_record("skill_0123456789ab", "skill", adapter="skill")], {})
    create_historical_marker(database, table, value)
    before_marker, before_rows = marker(database, table), snapshot(database, rows)
    reopened = reopen()
    if kind == "registry":
        assert reopened.get("aibackend", "original") == {"value": "unchanged"}
    else:
        assert reopened.internal_get("skill_0123456789ab")["resource_id"] == "skill_0123456789ab"
    assert marker(database, table) == before_marker
    assert snapshot(database, rows) == before_rows
