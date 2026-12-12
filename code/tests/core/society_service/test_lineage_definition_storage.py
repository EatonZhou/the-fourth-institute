"""Relational graph cutover preserves identity, executable settings and references.

:module: spec.design-governance
"""
from tests.support.resident_lifecycle_operations_test_support import task_relation
import copy

import pytest

from management_portal.society_service.graph import graph_storage
from management_portal.society_service.lineage.data_runtime import RuntimeCASConflict
from management_portal.society_service.state_store import get_lineage_data_store
from tests.support.isa_test_support import ok
from tests.support.family_familize_test_support import charters, lineage, resident, future_creation_store  # noqa: F401


def test_definition_labels_are_descriptive(lineage):
    from management_portal.society_service.lineage.definition_contract import validate_definition

    definition = get_lineage_data_store().lineage_definition(lineage)
    definition.update(schema="writer-label", schema_version=456)
    assert validate_definition(definition) == definition
    definition["lineage_membership"] = "unknown"
    with pytest.raises(ValueError, match="membership"):
        validate_definition(definition)


class RollbackTrial(Exception):
    pass


def test_graph_batches_preserve_watch_and_handoff_transitions(lineage):
    """Batched rows keep JSON settings, observation changes and item deletion."""
    state = get_lineage_data_store()
    with pytest.raises(RollbackTrial), state.database.transaction() as c:
        value = state.lineage_definition(lineage)
        node = 'event_source_123456789abc'
        route, watch, handoff = 'wire_123456789abc', 'wire_223456789abc', 'handoff_123456789abc'
        value['program'] = {'schema': graph_storage.PROGRAM_SCHEMA,
            'components': [{'id': node, 'kind': 'event_source', 'config': {}}],
            'wires': [{'id': route, 'kind': 'route', 'source': node, 'target': node,
                       'config': {'nested': [1, {'keep': True}]}},
                      {'id': watch, 'kind': 'watch', 'source': node, 'source_port': 'watch', 'target': route}]}
        value['edges'] = [{'id': handoff, 'type': 'handoff', 'source': node, 'target': node,
                           'items': [{'item_id': 'item', 'transfer': {'mode': 'direct', 'method': 'direct',
                                     'parameters': {'keep': ['a']}}}]}]
        graph_storage.put(c, lineage, value)
        before = graph_storage.read_many(c, [lineage])[lineage]
        token = c.execute('SELECT ctid::text token FROM lineage_edges WHERE edge_id=%s', (route,)).fetchone()['token']
        graph_storage.put(c, lineage, value)
        assert c.execute('SELECT ctid::text token FROM lineage_edges WHERE edge_id=%s', (route,)).fetchone()['token'] == token
        assert graph_storage.read_many(c, [lineage])[lineage] == before
        value['program']['wires'][1].update(kind='route', target=node)
        value['edges'][0]['items'] = []
        graph_storage.put(c, lineage, value)
        assert c.execute('SELECT target_edge_id FROM lineage_edges WHERE edge_id=%s', (watch,)).fetchone()['target_edge_id'] is None
        assert not c.execute('SELECT * FROM lineage_handoff_items WHERE edge_id=%s', (handoff,)).fetchall()
        raise RollbackTrial()


def test_relational_graph_preserves_family_and_changes_only_edited_rows(lineage, charters):
    """关系型图存储保留 Family 门面节点，只重写改动过的行"""
    member = resident(lineage, "Member")
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [member], "title": "Relational Family"})
    state = get_lineage_data_store()
    with pytest.raises(RollbackTrial), state.database.transaction() as c:
        before = graph_storage.read_many(c, [lineage])[lineage]
        assert family["facade_resident_id"] in {n["id"] for n in before["nodes"]}
        assert c.execute("SELECT count(*) n FROM lineage_nodes WHERE node_id=%s", (member,)).fetchone()["n"] == 1
        component = before["program"]["components"][0]
        untouched = c.execute("SELECT ctid::text token FROM lineage_components WHERE node_id=%s", (component["id"],)).fetchone()["token"]
        value = copy.deepcopy(before)
        value["program"]["components"] = list(reversed(value["program"]["components"]))
        graph_storage.put(c, lineage, value)
        assert c.execute("SELECT ctid::text token FROM lineage_components WHERE node_id=%s", (component["id"],)).fetchone()["token"] == untouched
        raise RollbackTrial()


def test_missing_resident_reference_rolls_back_entire_graph(lineage):
    """图中引用不存在的 Resident 时整张图写入回滚"""
    from psycopg.errors import ForeignKeyViolation
    state = get_lineage_data_store()
    endpoint = resident(lineage, 'Registered endpoint')
    before = state.lineage_definition(lineage)
    candidate = copy.deepcopy(before)
    # A nodes entry declares an identity. An edge may reference only a
    # declared endpoint, even when the graph and its edges commit together.
    candidate.setdefault('edges', []).append({'id': 'edge_ffffffffffff', 'kind': 'inheritance',
                               'source': endpoint, 'target': 'resident_ffffffffffff'})
    with pytest.raises(ForeignKeyViolation):
        state.put_lineage_definition(lineage, candidate, {})
    assert state.lineage_definition(lineage) == before


def test_deleted_lineage_rejects_late_definition_write(lineage):
    """Lineage 删除后迟到的定义写入被拒绝，删除时间和删除人保留"""
    state = get_lineage_data_store()
    before = state.lineage_definition(lineage)
    state.remove_lineage(lineage, deleted_by='sample_admin')
    with pytest.raises(RuntimeCASConflict, match='Lineage has been deleted'):
        state.put_lineage_definition(lineage, before, {})
    with state.database.read() as c:
        from management_common.state import deletions
        row = deletions.get(c, 'lineage', lineage)
        assert c.execute('SELECT 1 FROM lineages WHERE lineage_id=%s', (lineage,)).fetchone() is None
        assert row['deleted_at'] and row['deleted_by'] == 'sample_admin'




def test_deleting_workspace_owner_deletes_nested_bindings_and_keeps_external_workspace(lineage, tmp_path):
    """删除 created 所有者注销嵌套工作区及引用，外部绑定与读者执行保持不变。"""
    from management_portal.resources.workspace.dependencies import require_active_workspaces
    from management_portal.resources.workspace.store import get_workspace_store
    state = get_lineage_data_store()
    owner, member = resident(lineage, 'Workspace owner'), resident(lineage, 'Workspace reader')
    record = state.resident_record(owner)
    execution_before = state.resident_execution_record(member)
    ws = get_workspace_store()
    with state.database.read() as c:
        original = {r['workspace_id'] for r in c.execute('SELECT workspace_id FROM resident_workspace_bindings WHERE resident_id=%s', (member,)).fetchall()}
        operations_before = c.execute(f'SELECT * FROM {task_relation()} WHERE resident_id=%s ORDER BY operation_id', (member,)).fetchall()
        assert operations_before == []
    nested, external, unused = 'workspace_0123456789ab', 'workspace_0123456789ac', 'workspace_0123456789ad'
    ws.ensure(nested, record['owned_workspace']['path'] + '/family_memory', owner_id=owner)
    ws.ensure(unused, record['owned_workspace']['path'] + '/unused', owner_id=owner)
    ws.ensure(external, str(tmp_path / 'shared'))
    with state.database.transaction() as c:
        require_active_workspaces([nested, external], connection=c)
        c.execute('INSERT INTO resident_workspace_bindings(resident_id,workspace_id,purpose) VALUES(%s,%s,%s),(%s,%s,%s)',
                  (member, nested, 'Family memory', member, external, 'Shared work'))
    before = ws.rows([nested, external])
    tombstone = {'resident_id': owner, 'deleted_at': '2026-10-10T00:00:00Z', 'deleted_by': 'sample_admin'}
    state.remove_residents([tombstone])
    assert ws.rows([external]) == {external: before[external]}
    assert ws.rows([nested, unused, record['owned_workspace_id']]) == {}
    history = ws.rows([nested, unused, record['owned_workspace_id']], include_deleted=True)
    assert set(history) == {nested, unused, record['owned_workspace_id']}
    assert all(row['deleted_at'] and row['deleted_by'] == 'sample_admin' for row in history.values())
    assert state.remove_residents([tombstone]) == []
    from management_common.state import deletions
    from management_portal.society_service.resident.workspace_storage import cleanup_deleted_workspace_bindings
    with state.database.read() as c:
        deleted = deletions.get(c, "workspace", nested)
    cleanup_deleted_workspace_bindings([deleted], deleted["cause"])
    with state.database.read() as c:
        assert {r['workspace_id'] for r in c.execute('SELECT workspace_id FROM resident_workspace_bindings WHERE resident_id=%s', (member,)).fetchall()} == original | {external}
        operations = c.execute(f'SELECT * FROM {task_relation()} WHERE resident_id=%s ORDER BY operation_id', (member,)).fetchall()
        assert len(operations) == 1
        operation = operations[0]['operation_id']
        from management_common.tasks.store import read_task
        receipt = read_task(c, "society.workspace_document", operation)
        assert receipt['subject'] == member and receipt['state'] == 'queued'
        from management_common.json_columns import json_value
        assert json_value(operations[0]['payload_json']) == {
            'steps': [{'kind': 'workspace_document', 'resident_id': member}], 'next_step': 0,
        }
    assert state.resident_record(member)['intake_open'] is True
    assert state.resident_execution_record(member) == execution_before
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    assert get_directory_cleanup_store().status(owner_id=owner)
