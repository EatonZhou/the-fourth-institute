"""Directory retention resumes a frozen Project deletion in the resource owner.

:module: resource.service
:design: decision_4648f7fa3295
"""
import threading
from unittest.mock import Mock

import pytest

from management_portal import resources
from management_portal.resources import project_deletion_effects as effects
from management_portal.resources.server import ResourceServiceServer
from management_portal.resources.transport import ResourceServiceClient
from management_portal.society_service import project_domain
from tests.support.project_deletion_test_support import _configure_project
from tests.support.runtime_configuration_support import configure_runtime


def test_index_only_legacy_receipt_via_directory_maintenance_socket(tmp_path, monkeypatch):
    _configure_project(monkeypatch, tmp_path)
    project_domain.delete_project('Example', 'original')
    registry = effects.get_registry_store()
    from management_common.state import deletions
    from management_common.tasks import store
    from management_common.tasks.schema import task_table
    from tests.support.project_deletion_test_support import isolated_cleanup_worker
    kind = deletions.cleanup_kind('SocietyService')
    with registry.database.transaction() as conn:
        cause = deletions.get(conn, 'project', 'Example')['cause']
        conn.execute(f"UPDATE {task_table()} SET payload=payload #- '{{project,deletion_id}}' "
                     "WHERE kind=%s AND task_id=%s", (kind, cause))
        attempt = store.claim_one(conn, 'first-attempt', kind, cause, owner_service='SocietyService', lease_seconds=60)
        completed = {name: None for name in attempt['payload']['effects'] if name != 'index'}
        assert store.finish(conn, attempt, delay=.001, error='interrupted', progress={'effects': completed})
    receipt = effects.status_for_actor('Example', 'original')
    worker = isolated_cleanup_worker(monkeypatch)

    configure_runtime(signing_key_path=tmp_path / 'rpc.key', component='resource', isa_routing='socket')
    owner = resources.get_resource_service()
    monkeypatch.setattr(ResourceServiceServer, '_start_warmup', lambda self: None)
    monkeypatch.setattr(ResourceServiceServer, '_start_background_maintenance', lambda self: None)
    server = ResourceServiceServer(tmp_path / 'resource.sock', service=owner, publisher=Mock())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = ResourceServiceClient(server.socket_path, timeout=5)
        caller = threading.current_thread()
        monkeypatch.setattr(resources, 'get_resource_service',
                            lambda: client if threading.current_thread() is caller else owner)
        params = {'project_id': 'Example', 'deleted_by': 'original', 'deleted_at': receipt['deleted_at']}
        method = 'resource.resume_project_deletion_effects'
        with pytest.raises(PermissionError):
            client._exchange(method, {**params, 'actor': 'original'})
        with pytest.raises(PermissionError):
            server.authenticate(method, {'actor': 'directory-retention'}, None)
        for changed in ({'deleted_by': 'other'}, {'deleted_at': 'old'}, {'deletion_id': 'old'}):
            with pytest.raises(ValueError, match='generation|actor'):
                client.resume_project_deletion_effects(**{**params, **changed})
        assert effects.status_for_actor('Example', 'original') == receipt
        worker(cause)
        result = effects.status_for_actor('Example', 'original')
        assert result['effects']['status'] == 'complete', result['effects']['errors']
        assert result['effects']['completed'] == {**completed, 'index': result['effects']['completed']['index']}
        assert result['effects']['attempts'] == 2
        assert result['deleted_at'] == receipt['deleted_at'] and result['deleted_by'] == 'original'
        with store.database().readonly_snapshot() as conn:
            saved = store.read_task(conn, kind, cause)
        assert saved['progress']['effects'] == result['effects']['completed'] and saved['state'] == 'succeeded'
        assert client.resume_project_deletion_effects(**params) == result['effects']

        from tests.support.registry_support import write_projects
        write_projects({'projects': [{'id': 'Example', 'description': 'replacement'}]})
        with pytest.raises(ValueError, match='generation|actor'):
            client.resume_project_deletion_effects(**params)
        with store.database().readonly_snapshot() as conn:
            saved = store.read_task(conn, kind, cause)
        assert saved['progress']['effects'] == result['effects']['completed'] and saved['state'] == 'succeeded'
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
