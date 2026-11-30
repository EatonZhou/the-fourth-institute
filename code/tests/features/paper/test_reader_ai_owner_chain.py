"""Reader AI integration using existing disposable cross-owner fixture.

No production identities or model traffic. Each owner below is the real local
implementation. External sockets remain forbidden; subprocess access is restored
only to launch the browser, whose HTTP requests are bridged to disposable ASGI.


:module: platform.core

:feature: workbench
"""
from tests.support.reader_ai_owner_chain_test_support import bind_paper, seed_legacy
from tests.support.runtime_configuration_support import configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path
import subprocess
_REAL_POPEN = subprocess.Popen
from tests.support.cross_owner_storage_test_support import owners, ACTOR






def test_reader_discussion_real_binding(owners, monkeypatch):
    from management_portal.web.portal_ui_state import get_portal_ui_state_store
    monkeypatch.setattr(get_portal_ui_state_store(), 'key_lock_root', owners.root / 'ui-locks')
    from management_portal.web.views import resident_workspace_adapter as adapter
    native = bind_paper(owners, monkeypatch)
    scope=adapter._workspace_identity(ACTOR, 'paper', 'paper-reader:paper_0123456789ab:00000000-0000-4000-8000-000000000001')
    assert native.lookup('paper', actor=ACTOR, resident_scope=scope['resident_scope']) == {}
    result=seed_legacy(owners, scope['resident_scope'])
    assert result['lineage_id'] == owners.lineage_id
    assert result['resident_id'] != owners.resident_id
    assert native.lookup('paper', actor=ACTOR, resident_scope=scope['resident_scope']) == result


def test_reader_legacy_prepare_http_scope_isolation(owners, monkeypatch, tmp_path):
    import json, subprocess, os, tempfile
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    from management_portal.web.portal_ui_state import get_portal_ui_state_store
    monkeypatch.setattr(get_portal_ui_state_store(), 'key_lock_root', owners.root / 'ui-locks')
    monkeypatch.setenv('TMPDIR', str(tmp_path))
    from pathlib import Path
    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.responses import HTMLResponse
    from starlette.testclient import TestClient
    from management_portal.web import asgi, web_accounts, http_auth, web_resources; from management_portal.features.paper import store as paper_store, resources as paper_resources; from management_portal.web.views import resident_workspace_adapter
    monkeypatch.setattr(resident_workspace_adapter, 'PORTAL_ROOT', tmp_path)
    from management_portal.features.paper import resource_provider as paper_provider
    from management_portal.features.paper.reader_service import production_service
    from management_portal.resources.directory.registrations import register_owned
    from tests.support.session_router_trust_boundary_test_support import _configure_portal_session
    from playwright.sync_api import sync_playwright
    bind_paper(owners, monkeypatch)
    from tests.support.reader_ai_execution_support import install_execution_support
    support=install_execution_support(owners,monkeypatch,tmp_path,response_text='Synthetic Reader answer.')
    # Same real Resource owner; do not bypass Reader authorization.
    paper_provider.install_resolver(owners.resource)
    monkeypatch.setattr(paper_resources, 'get_resource_service', lambda: owners.resource)
    monkeypatch.setattr(web_resources, 'get_resource_service', lambda: owners.resource)
    bundle = tmp_path/'paper'; bundle.mkdir()
    paper_id='paper_0123456789ab'
    repo=Path(__file__).resolve().parents[3]
    (bundle/'paper.pdf').write_bytes((repo/'tests/fixtures/paper-synthetic-means.pdf').read_bytes())
    (bundle/'manifest.json').write_text(json.dumps({'paper_id':paper_id,'title':'Isolated single paper','files':{'pdf':'paper.pdf'}}))
    register_owned('paper',paper_id,[bundle])
    store=paper_store.PaperStore(tmp_path)
    monkeypatch.setattr(paper_store,'PAPER_STORE',store)
    monkeypatch.setattr(paper_resources,'PAPER_STORE',store)
    from management_portal.features.paper.resource_index import PaperManifestAdapter
    paper_index = PaperManifestAdapter()
    owners.index.adapter_layer.adapters[paper_index.name] = paper_index
    record = paper_index._record_for_manifest(bundle/'manifest.json')
    owners.index_store.publish_snapshot('paper', [record], {})
    from management_portal.permission_system.facts import collect_portal_facts
    owners.permissions.instance.sync(collect_portal_facts(owners.resource))
    _configure_portal_session(tmp_path, monkeypatch, owners.access)
    token=web_accounts._issue_session_token(ACTOR)
    document=production_service().open(ACTOR,paper_id)['document']
    document={k:document[k] for k in ('paper_id','attachment_id','attachment_version')}
    # Reader now borrows the persistent Paper Chat (covered in research_joint).
    # Historical single-paper discussions retain their owner/authorization API.
    app=Starlette(routes=[Route('/{path:path}',asgi.portal_http,methods=['GET','POST'])])
    from management_portal.workbench.store import Store
    def roles(): return Store().get('workbench_030303030177',ACTOR)['bindings']['main']['residents']
    request={'surface':'paper','workspace_key':'paper-reader:'+paper_id+':00000000-0000-4000-8000-000000000001',
        'message':'Inspect selected text','context':{'expected_principal':ACTOR,'document':document,'selection':'Synthetic selection'}}
    headers={'Cookie':http_auth._SESSION_COOKIE+'='+token,'Origin':'http://localhost'}
    with TestClient(app,base_url='http://localhost') as http:
        readonly=http.post('/chat-workspace/api/prepare',json={**request,'read_only':True},headers=headers)
        assert readonly.status_code==200, readonly.text
        assert readonly.json()['resident_id']==''
        assert len(roles())==1
        from management_portal.web.views.resident_workspace_adapter import _workspace_identity
        seed_legacy(owners, _workspace_identity(ACTOR, 'paper', request['workspace_key'])['resident_scope'])
        first=http.post('/chat-workspace/api/prepare',json=request,headers=headers)
        assert first.status_code==200,first.text
        resident=first.json()['resident_id']
        assert resident and first.json()['lineage_id']==owners.lineage_id
        assert len(roles())==2
        followup=http.post('/chat-workspace/api/prepare',json=request,headers=headers)
        assert followup.status_code==200 and followup.json()['resident_id']==resident
        assert len(roles())==2
        independent_request={**request,'workspace_key':request['workspace_key'][:-1]+'2'}
        independent=http.post('/chat-workspace/api/prepare',json=independent_request,headers=headers)
        assert independent.status_code==400 and '新建个人研究' in independent.json()['message'],independent.text
        assert len(roles())==2
        stale=http.post('/chat-workspace/api/prepare',json={**request,'context':{**request['context'],'expected_principal':'someone-else'}},headers=headers)
        assert stale.status_code==403,stale.text
        mismatch=http.post('/chat-workspace/api/prepare',json={**request,'workspace_key':request['workspace_key'].replace(paper_id,'paper_222222222222')},headers=headers)
        assert mismatch.status_code==400,mismatch.text
        before=len(roles())
        owners.permissions.deny(ACTOR,paper_id)
        denied=http.post('/chat-workspace/api/prepare',json={**request,'read_only':True},headers=headers)
        assert denied.status_code==400 and denied.json()['code']=='operation.invalid',denied.text
        assert len(roles())==before
        anonymous=http.post('/chat-workspace/api/prepare',json=request,headers={'Origin':'http://localhost'})
        assert anonymous.status_code==401,anonymous.text
        assert not support.transport.turns, 'preparing a legacy binding dispatches no model work'
