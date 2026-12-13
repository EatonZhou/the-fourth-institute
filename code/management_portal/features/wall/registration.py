"""Protect WALL registration and deletion in the board transaction."""
from uuid import uuid4

from management_common.state import deletions

from management_common.resource.lifecycle import LifecycleStore, current_lifecycle, record_allocation


def enlist(connection, key, parent):
    if deletions.get(connection, "wall", key):
        raise ValueError("该 WALL 工程 ID 已注销")
    scope = current_lifecycle()
    if not scope:
        return
    lifecycle = LifecycleStore()
    lifecycle.assert_open(scope, connection=connection)
    # The generic allocation table has one namespace. Never co-opt a Portal
    # Project of the same name or transfer an allocation from another scope.
    from management_portal.resources import project_registry
    if any(row['id'] == key for row in project_registry.projects_readonly()):
        raise ValueError('WALL fixture ID collides with a registered Portal Project')
    # Reuse leaves either no allocation or this open scope's, unreleased.
    lifecycle.prepare_name_reuse(key, connection=connection)
    record_allocation(key, scope_id=scope, connection=connection, require_owner=True)


def record_removal(connection, key, parent, actor, authority):
    lifecycle = LifecycleStore()
    allocation = connection.execute(
        f'SELECT scope_id FROM "{lifecycle.db.schema}".allocations WHERE resource_id=%s AND NOT released',
        (key,)).fetchone()
    from management_portal.hatg.kernel import current_instruction_id
    cause = f"{authority}:{current_instruction_id() or uuid4().hex}"
    if not deletions.record(connection, "wall", key, project_id=parent, parent_id=parent,
                            deleted_by=actor, cause=cause, owner_id=allocation["scope_id"] if allocation else ""):
        raise ValueError("WALL registration already has a deletion record")
