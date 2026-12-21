"""
:module: lineage.service
"""
import pytest

from management_portal.society_service.resident import workspace_registration
from management_portal.society_service.state_store import LineageDataStore
from tests.support.lineage_catalog_test_support import LINEAGE_ID, _lineage_definition, _record

FIRST = "resident_111111111111"
SECOND = "resident_222222222222"


def test_resident_search_reads_only_directory_facts(monkeypatch, tmp_path):
    """搜索只读一次目录，保留个人归属、最近工作排序和指定顺序。

    :design: decision_d19b9909a674, decision_71aa039e3211
    """
    from contextlib import nullcontext
    from unittest.mock import Mock

    from management_portal.society_service.lineage import storage
    from management_portal.society_service.resident import access, catalog, protocol
    from management_portal.society_service.workflow import workflow_delivery_policy
    from tests.support.database_test_support import guard_queries

    store = LineageDataStore()
    store.put_lineage_definition(LINEAGE_ID, _lineage_definition(), {})
    store.put_resident_record(FIRST, dict(_record(FIRST), title="First", updated_at="2026-10-01T00:00:00Z"))
    store.put_resident_record(SECOND, dict(_record(SECOND), title="Second", personal_owner_id="sample_admin",
                                           last_turn_usage_at="2026-10-02T00:00:00Z"))
    pending = "resident_333333333333"
    store.put_resident_record(pending, dict(_record(pending), registration_state="resource_pending"))
    directory = catalog.ResidentCatalog(tmp_path, store)
    monkeypatch.setattr(catalog, "get_catalog", lambda: directory)
    monkeypatch.setattr(workflow_delivery_policy, "_read", lambda ids: [])

    def allowed(record, actor, operation):
        return not record.get("personal_owner_id") or record["personal_owner_id"] == actor

    monkeypatch.setattr(access, "actor_can_manage_residents", lambda actor: True)
    monkeypatch.setattr(access, "personal_access_reaches", allowed)
    folder = Mock(wraps=storage.lineage_folder_for_project)
    monkeypatch.setattr(storage, "lineage_folder_for_project", folder)
    costs = []
    with store.database.snapshot() as connection:
        statements = []
        guarded = guard_queries(connection, statements=statements)
        monkeypatch.setattr(store.database, "read", lambda: nullcontext(guarded))
        monkeypatch.setattr(store.database, "snapshot", lambda: nullcontext(guarded))

        def search(actor, **kwargs):
            statements.clear()
            folder.reset_mock()
            rows = protocol.search_residents(actor, **kwargs)["residents"]
            costs.append((len(statements), folder.call_count))
            return [(row["title"], row["lineage_title"]) for row in rows]

        first, second = ("First", "Catalog test"), ("Second", "Catalog test")
        assert search("sample_admin", q="catalog") == [second, first]
        assert search("sample_admin", resident_ids=[FIRST, pending, SECOND, FIRST]) == [first, second]
        assert search("someone_else") == [first]
    assert costs == [(1, 0)] * 3


def test_forward_directory_filters_before_authorization(monkeypatch, tmp_path):
    from management_portal.society_service.resident import access, catalog, directory_domain
    from management_portal.society_service.lineage import storage

    store = LineageDataStore()
    store.put_lineage_definition(LINEAGE_ID, _lineage_definition(), {})
    store.put_resident_record(FIRST, dict(_record(FIRST), title="First"))
    store.put_resident_record(SECOND, dict(_record(SECOND), title="Hidden", personal_owner_id="other"))
    directory = catalog.ResidentCatalog(tmp_path, store)
    monkeypatch.setattr(catalog, "get_catalog", lambda: directory)
    monkeypatch.setattr(storage, "lineage_folder_for_project", lambda *a, **kw: pytest.fail("unexpected folder"))
    seen = []
    def visible(record, actor, operation):
        seen.append(record["resident_id"])
        return not record.get("personal_owner_id")
    monkeypatch.setattr(access, "actor_can_manage_residents", lambda actor: True)
    monkeypatch.setattr(access, "personal_access_reaches", visible)
    def contacts(**kwargs):
        return directory_domain.list_resident_forward_targets("sample_admin", **kwargs)
    assert not contacts(scope_id="project:missing")["lineages"]
    assert not contacts(lineage_id="lineage_999999999999")["targets"]
    assert not seen
    assert contacts(scope_id="system")["lineages"] == [{"id": LINEAGE_ID, "title": "Catalog test"}]
    assert sorted(seen) == [FIRST, SECOND]
    assert [r["resident_id"] for r in contacts(lineage_id=LINEAGE_ID)["targets"]] == [FIRST]
    assert contacts(resident_id=FIRST)["target"]["title"] == "First"
    with pytest.raises(PermissionError):
        contacts(resident_id=SECOND)
    with pytest.raises(KeyError):
        contacts(resident_id="resident_999999999999")


def test_activity_identity_read_preserves_order_without_workspace_reads(monkeypatch):
    """批量读取 Resident 身份记录时按请求顺序去重，且不读取 Workspace 路径

    :design: decision_71aa039e3211
    :design-point:
    """
    from management_portal.society_service import resource_client

    store = LineageDataStore()
    store.put_lineage_definition(LINEAGE_ID, _lineage_definition(), {})
    for rid in (FIRST, SECOND):
        store.put_resident_record(rid, _record(rid))
    expected = {item['resident_id']: item for item in store.residents_by_id([FIRST, SECOND])}

    def unrelated_view(*args, **kwargs):
        raise AssertionError('activity identity read assembled an unrelated view')

    monkeypatch.setattr(workspace_registration, 'registered_paths', unrelated_view)
    records = store.resident_identity_records([SECOND, FIRST, SECOND, 'resident_ffffffffffff'])
    assert [item['resident_id'] for item in records] == [SECOND, FIRST]
    for item in records:
        assert all(expected[item['resident_id']][key] == value for key, value in item.items())
        assert 'workspace_path' not in item and 'watchboard' not in item
        assert item['backend'] == 'codex'
        assert item['lineage_id'] == LINEAGE_ID


def test_resident_reference_has_one_persisted_identity(tmp_path):
    """Resident 节点只以 node_id 持久化身份，移出画布或删除 Lineage 后身份记录仍保留"""
    store = LineageDataStore()
    store.put_lineage_definition(LINEAGE_ID, _lineage_definition(), {})
    for rid in (FIRST, SECOND):
        store.put_resident_record(rid, _record(rid))
    definition = _lineage_definition(
        nodes=[{"id": FIRST, "x": 12, "y": 34}, {"id": SECOND}],
        edges=[{"id": "edge_inherit", "source": FIRST, "target": SECOND, "type": "inheritance"}],
    )
    store.put_lineage_definition(LINEAGE_ID, definition, {})
    store.upsert_layout_positions(
        LINEAGE_ID, [{"object_id": FIRST, "x": 12, "y": 34}], updated_at="2026-10-11T05:00:00Z",
    )
    store.put_lineage_runtime(LINEAGE_ID, {"nodes": {FIRST: {"status": "idle"}, SECOND: {"status": "running"}}})
    graph = store.lineage_definition(LINEAGE_ID)
    assert {key: graph["nodes"][0][key] for key in ("id", "x", "y")} == {"id": FIRST, "x": 12.0, "y": 34.0}
    assert graph["edges"][0]["source"] == FIRST
    with store.database.read() as connection:
        columns = [
            row[0]
            for row in connection.execute(
                'SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name=%s ORDER BY ordinal_position',
                ("lineage_nodes",),
            )
        ]
        assert "node_id" in columns and "resident_id" not in columns
        assert store.lineage_snapshot(LINEAGE_ID)[1]["nodes"] == {}
        row = connection.execute('SELECT node_id,node_type FROM lineage_nodes WHERE node_id=%s', (FIRST,)).fetchone()
        assert row["node_id"] == FIRST and row["node_type"] == "resident"
    assert _node_count(store) == 2
    graph["nodes"] = [graph["nodes"][0]]
    graph["edges"] = []
    store.put_lineage_definition(LINEAGE_ID, graph, {})
    assert store.lineage_snapshot(LINEAGE_ID)[1]["nodes"] == {}
    assert _node_count(store) == 2  # Removed canvas membership preserves the identity.
    from management_portal.resource_composition import initialize_installed_dependencies
    with store.database.transaction() as connection:
        initialize_installed_dependencies(connection)
    with pytest.raises(ValueError, match="Retire the member Residents"):
        store.remove_lineage(LINEAGE_ID, deleted_by="sample_admin")
    assert _node_count(store) == 2
    store.remove_residents([{"resident_id": rid, "deleted_by": "sample_admin",
                             "deleted_at": "2026-10-11T06:00:00Z"} for rid in (FIRST, SECOND)])
    store.remove_lineage(LINEAGE_ID, deleted_by="sample_admin")
    assert _node_count(store) == 0
    assert all(store.resident_deletion(rid)["lineage_id"] == LINEAGE_ID for rid in (FIRST, SECOND))


def _node_count(store):
    with store.database.read() as connection:
        return connection.execute("SELECT COUNT(*) AS count FROM lineage_nodes WHERE lineage_id=%s", (LINEAGE_ID,)).fetchone()["count"]


@pytest.mark.parametrize("alias", ["node_id", "resident_id"])
def test_graph_reference_rejects_duplicate_identity_fields(tmp_path, alias):
    """Lineage 图节点另带 node_id 或 resident_id 字段时拒绝保存，定义保持不变"""
    store = LineageDataStore()
    store.put_lineage_definition(LINEAGE_ID, _lineage_definition(), {})
    for rid in (FIRST, SECOND):
        store.put_resident_record(rid, _record(rid))
    definition = _lineage_definition(nodes=[{"id": FIRST}])
    store.put_lineage_definition(LINEAGE_ID, definition, {})
    before = store.lineage_definition(LINEAGE_ID)
    definition["nodes"][0][alias] = FIRST
    with pytest.raises(ValueError, match="Unknown Resident graph projection fields"):
        store.put_lineage_definition(LINEAGE_ID, definition, {})
    assert store.lineage_definition(LINEAGE_ID) == before
