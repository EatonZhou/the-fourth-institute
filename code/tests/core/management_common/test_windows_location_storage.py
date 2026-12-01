"""Windows path semantics at the JSON/Project persistence boundary.

:module: platform.core
"""
import json
from pathlib import PureWindowsPath
from types import SimpleNamespace

import pytest


@pytest.fixture
def windows_locations(tmp_path, monkeypatch):
    from tests.support.instance_test_support import select_instance
    from management_common import location_records; from management_common.instance import locations as instance_locations; from management_common.directory import paths as directory_paths
    select_instance(monkeypatch, tmp_path / 'instance')

    class NativePath(PureWindowsPath):
        def resolve(self):
            return self

    instance = SimpleNamespace(area=lambda area: NativePath('C:/TFI/instance/data') / area)
    monkeypatch.setattr(location_records, 'Path', NativePath)
    monkeypatch.setattr(instance_locations, 'Path', NativePath)
    monkeypatch.setattr(instance_locations, 'current_instance', lambda: instance)
    monkeypatch.setattr(directory_paths, 'current_instance', lambda: instance)
    return instance


@pytest.mark.parametrize('path', ['C:/TFI/instance/data/projects/AI员工', r'C:\TFI\instance\data\projects\AI员工'])
def test_json_writer_keeps_windows_area_locations_and_external_paths(windows_locations, path):
    from management_common.json_columns import json_text, json_value
    external = ['D:/Research/Shared', r'\\server\share\Documents']
    document = {'path': path, 'description': path, 'paths': external}
    stored = json.loads(json_text(document))
    assert stored == {**document, 'path': 'projects:AI员工'}
    assert json_value(stored)['path'] == 'C:/TFI/instance/data/projects/AI员工'


def test_project_edit_keeps_windows_persisted_references(windows_locations):
    from management_portal.resources import project_registry
    from management_portal.resources.registry_store import get_registry_store
    registry = get_registry_store()
    registry.install()
    record = {'id': 'AI员工', 'path': 'projects:AI员工', 'description': 'before',
              'directory': {'owner_id': 'AI员工'}}
    with registry.writer('project_registry') as writer:
        writer.put('project_registry', 'projects', {'projects': [record]})
    with project_registry.mutate() as payload:
        assert payload['projects'][0]['path'] == 'C:/TFI/instance/data/projects/AI员工'
        payload['projects'][0]['description'] = 'after'
    with registry.database.read_current() as connection:
        raw = connection.execute("SELECT document_json FROM current_resource_documents WHERE collection='project_registry' AND document_id='projects'").fetchone()[0]
    assert raw['projects'] == [{**record, 'description': 'after'}]
