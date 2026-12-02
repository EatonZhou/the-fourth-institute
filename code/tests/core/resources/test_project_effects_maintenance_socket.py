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
    with registry.writer(effects.COLLECTION) as writer:
        receipt = writer.get(effects.COLLECTION, 'Example')
        receipt.pop('deletion_id')
        completed = {name: None for name, _ in effects._effects() if name != 'index'}
        receipt['effects'].update(completed=completed, attempts=1, errors={'index': 'interrupted'})
        writer.put(effects.COLLECTION, 'Example', receipt)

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
            with pytest.raises(ValueError, match='no longer current'):
                client.resume_project_deletion_effects(**{**params, **changed})
        assert registry.get(effects.COLLECTION, 'Example') == receipt
        result = effects.run('Example')
        assert result['effects']['status'] == 'complete', result['effects']['errors']
        assert result['effects']['completed'] == {**completed, 'index': result['effects']['completed']['index']}
        assert result['effects']['attempts'] == 2
        assert result['deleted_at'] == receipt['deleted_at'] and result['deleted_by'] == 'original'
        assert registry.get(effects.COLLECTION, 'Example') == result
        assert effects.run('Example') == result

        from tests.support.registry_support import write_projects
        write_projects({'projects': [{'id': 'Example', 'description': 'replacement'}]})
        with pytest.raises(ValueError, match='no longer current'):
            client.resume_project_deletion_effects(**params)
        assert registry.get(effects.COLLECTION, 'Example') == result
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
