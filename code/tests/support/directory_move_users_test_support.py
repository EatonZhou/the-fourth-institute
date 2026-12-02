"""Shared test fixtures for directory move users."""

from pathlib import Path
from types import SimpleNamespace
import os
import pytest
from management_portal.society_service.resident import catalog as resident_catalog, domain as resident_domain, workspace_domain as resident_workspace_domain, execution_work as resident_execution_work; from management_portal.society_service import execution_client
from management_portal.society_service.script_runs import service as scripts, store as script_store
from tests.support.resident_creation_test_support import future_creation_store, _new_session_payload
from tests.support.permission_test_support import enable


@pytest.fixture(params=['resident', 'lineage'])
def users(future_creation_store, monkeypatch, tmp_path, request):
    permissions = enable(monkeypatch)
    permissions.users('alice', 'bob')
    from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope
    scope = LifecycleStore().open('move-users', actor='alice', run_id='move-users', case_id='move-users')
    with lifecycle_scope(scope, actor='alice'):
        records = [resident_domain.register_resident(_new_session_payload(title), actor)
                   for title, actor in [('Moving', 'alice'), ('Bound elsewhere', 'bob'), ('Cwd elsewhere', 'bob')]]
    moving, bound, cwd = records
    source = Path(moving['workspace_path'])
    if request.param == 'resident':
        from management_portal.society_service.resident.record_domain import resident_folder_path
        source = resident_folder_path(moving)
    resident_workspace_domain.add_resident_reference_workspace(
        bound['resident_id'], moving['owned_workspace']['path'], 'bob',
        workspace_id=moving['owned_workspace_id'])
    for record in records:
        resident_execution_work.write(record, {
            'execution_id': 'execution-' + record['resident_id'], 'actor': record['created_by'],
            'submitted_at': scripts.now(), 'prompt_cwd': str(source / 'workspace') if record == cwd else '',
        })
    # This Resident was deliberately closed before the move.
    database = resident_catalog.get_catalog().state_store.database
    database.write(lambda c: c.execute('UPDATE residents SET intake_open=FALSE WHERE resident_id=%s', (cwd['resident_id'],)))
    script_store.admit({'script_run_id': 'external-script', 'status': 'running',
        'lineage_id': bound['lineage_id'], 'caller_id': 'bob', 'cwd': str(source / 'workspace'),
        'path': str(tmp_path / 'external.py'), 'started_at': scripts.now(), 'unit': 'isolated'})
    cancelled = []
    def cancel(execution_id, *, actor, **kwargs):
        record = next(r for r in records if execution_id == 'execution-' + r['resident_id'])
        assert actor == record['created_by']
        cancelled.append(record['resident_id'])
        return {'status': 'cancelled'}
    client = execution_client.service().client
    monkeypatch.setattr(execution_client, 'service', lambda: SimpleNamespace(client=client,
        cancel=cancel, wait=lambda execution_id, **kw: {'status': 'cancelled'}))
    monkeypatch.setattr(scripts.runtime, 'RUN_ROOT', tmp_path / 'script-runs')
    monkeypatch.setattr(scripts, '_stop_run', lambda record, result: True)
    monkeypatch.setattr(scripts, 'revoke', lambda record: None)
    return SimpleNamespace(records=records, source=source, cancelled=cancelled, database=database)


def cross_device(monkeypatch, source):
    stat = Path.stat
    def changed(path, *args, **kwargs):
        result = stat(path, *args, **kwargs)
        if path == source:
            values = list(result)
            values[2] += 1
            return os.stat_result(values)
        return result
    monkeypatch.setattr(Path, 'stat', changed)
