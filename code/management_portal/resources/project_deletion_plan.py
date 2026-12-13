"""Freeze the project cleanup steps and their receipt in the deleting transaction."""
from management_common.tasks import store as task_store
from management_common.tasks.kinds import cleanup_kind

from .directory.deletion_receipts import record_removal


def freeze(connection, project_id, project, receipt, cause):
    from management_common.state import deletions
    actor=receipt["deleted_by"]
    record_removal(connection,"project",project_id,actor=actor,title=project.get("title") or project_id,
                   deleted_at=receipt["deleted_at"],project_id=project_id)
    record=deletions.get(connection,"project",project_id)
    if record["cause"]!=cause or record["deleted_by"]!=actor:
        raise ValueError("Project deletion generation changed")
    facts={key:value for key,value in receipt.items() if key!="effects"}
    changed=task_store.record(connection, cleanup_kind("SocietyService"), cause, match=task_store.Match(actor=actor, admitted_here=True),
                              merge={"payload": {"project": facts, "effects": [name for name, _ in deletion_effects()]}},
                              touch=False)
    if changed != 1:
        raise ValueError("Committed project cleanup cannot acquire a new generation")


def _permissions(entry):
    from management_portal import permission_system
    return permission_system.unregister_resources(entry['resource_ids'])


def _index(entry):
    from . import get_resource_service
    index = get_resource_service()._index()
    for resource_id in entry.get('workbench_ids', ()):
        index.project_unregistered('workbench', resource_id)
    return index.project_unregistered('project', entry['project_id'])


def deletion_effects():
    from management_common.feature_contributions import contributions
    effects = [
        *[('relation:' + feature, lambda entry, relate=relate: relate(entry['project_id']))
          for feature, relate in contributions('project.relations')],
        ('permissions', _permissions),
    ]
    claimed = {name for name, _apply in effects} | {'index'}
    for feature, callbacks in contributions('project.deletion_effects'):
        for cursor, apply in callbacks.items():
            if not isinstance(cursor, str) or not cursor or cursor in claimed:
                raise ValueError(f'Duplicate or invalid Project deletion cursor from {feature}: {cursor}')
            claimed.add(cursor)
            effects.append((cursor, apply))
    return [*effects, ('index', _index)]
