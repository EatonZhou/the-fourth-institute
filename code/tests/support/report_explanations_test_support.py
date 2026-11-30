"""Shared test fixtures for report explanations."""

import hashlib
import json
from types import SimpleNamespace
import pytest
from management_portal.features.home_report import http as home_report_http; from management_portal import resources
from management_portal.features.home_report.explanations import ExplanationReports
from management_portal.features.home_report.store import ReportStore
from management_portal.permission_system.facts import Fact
from tests.support.permission_test_support import enable
from tests.support.workspace_rename_test_support import workspace, WID


@pytest.fixture
def explanations(workspace, monkeypatch, tmp_path):
    workspace.service._index().project_registered = lambda *args, **kw: None
    permissions = enable(monkeypatch)
    permissions.users('alice', 'bob')
    permissions.place(Fact('workspace', WID))
    for actor in ('alice', 'bob'):
        permissions.grant(actor, WID, '@viewer')
    store = ReportStore(root=tmp_path / 'reports')
    from management_portal.features.home_report import resource_provider as provider
    monkeypatch.setattr(provider, 'ReportStore', lambda: store)
    monkeypatch.setattr(home_report_http, 'ReportStore', lambda: store)
    monkeypatch.setattr(resources, 'get_resource_service', lambda: workspace.service)
    monkeypatch.setattr(home_report_http.http_responses, '_serve_json', lambda request, status, body: (status, body))

    def put(name, value):
        data = json.dumps(value, ensure_ascii=False).encode() if isinstance(value, dict) else value
        (tmp_path / name).write_bytes(data)
        return {'address': WID + '/file/' + name, 'sha256': hashlib.sha256(data).hexdigest()}

    interaction = put('page.html', b'<html><body>Fixed page</body></html>')
    manifest = {'schema': 'portal-explanation/v1', 'title': 'Fixed explanation', 'summary': 'Fixed summary',
                'quality': 'high', 'revision': 7, 'interaction': interaction,
                'authoring_proof': {'id': 'existing-proof'}, 'result_target': interaction}
    ref = put('manifest.json', manifest)
    return SimpleNamespace(store=store, permissions=permissions, package=manifest, ref=ref,
                           put=put, workspace=workspace, api=ExplanationReports(store))
