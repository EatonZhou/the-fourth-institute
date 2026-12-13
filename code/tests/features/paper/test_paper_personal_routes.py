"""Personal paper routes enforce identity, visibility, and pagination.

:module: workflow.paper
"""
import json
import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
import urllib.request
import urllib.error

import pytest
from management_portal.features.paper import recent as paper_recent, search as paper_search; from management_portal.identity import presentation_store; from management_portal.web import web_accounts
from management_portal.identity.portal_session_auth import PortalSessionAuthority
from management_portal.society_service.shared.resource_index_store import IndexStore
from management_portal.resources.resource_index_records import ChangeSet, resource_record
from tests.support.resource_portal_routes_test_support import _QuietHandler


def test_populated_recent_and_favorites_cookie_routes(tmp_path, monkeypatch):
    store = IndexStore()
    ids = [f'paper_{i:012x}' for i in range(1, 5)]
    store.apply(ChangeSet(adapter='paper', upserts=tuple(resource_record(resource_id=i,
        resource_type='paper',adapter='paper',title='Synthetic '+i,attributes={
            'year':'2026','has_analysis':True,'has_pdf':False,'has_summary':False}) for i in ids)))
    monkeypatch.setattr(paper_search, 'get_resource_service', lambda: store)
    monkeypatch.setattr(paper_recent, 'deleted_resource_keys', lambda keys: set(keys) & {('paper', ids[2])})
    monkeypatch.setattr('management_portal.society_service.shared.resource_index_store.readable_flags',
        lambda rows,actor:[r['resource_id'] != ids[1] for r in rows])
    with presentation_store.database().transaction() as db:
        for actor, papers in [('alice',ids),('bob',[ids[0]])]:
            for i in papers:
                db.execute("INSERT INTO associations(actor,namespace,association_key,value_json,updated_at) VALUES (%s,%s,%s,'{}','2026-01-01T00:00:00Z')",(actor,paper_recent.NAMESPACE,i))
    presentation_store.set_favorite('alice','paper',ids[3],True)
    presentation_store.set_favorite('bob','paper',ids[0],True)
    key=tmp_path/'sessions';key.write_bytes(b'synthetic-session-key-for-tests-only')
    authority=PortalSessionAuthority(key,access_store=SimpleNamespace(is_active=lambda a:True,is_configured=lambda a:True,active_session_version=lambda a:0))
    monkeypatch.setattr(web_accounts,'_session_authority',lambda:authority)
    monkeypatch.setattr(web_accounts,'_portal_user_allowed',lambda a:a in ('alice','bob'))
    server=ThreadingHTTPServer(('127.0.0.1',0),_QuietHandler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    origin=f'http://127.0.0.1:{server.server_port}'
    def get(path,actor='alice'):
        headers={'Cookie':authority.cookie_name+'='+authority.issue(actor,max_age=600)} if actor else {}
        with urllib.request.urlopen(urllib.request.Request(origin+path,headers=headers)) as response:
            return json.load(response)
    try:
        first=get('/paper/api/recent-reading?limit=1&cursor=')
        assert [r['id'] for r in first['papers']] == [ids[3]]
        assert first['papers'][0]['favorite'] and first['next_cursor']
        second=get('/paper/api/recent-reading?limit=1&cursor='+urllib.parse.quote(first['next_cursor']))
        assert [r['id'] for r in second['papers']] == [ids[0]]
        assert second['next_cursor'] == ''
        assert [r['id'] for r in get('/paper/api/recent-reading?limit=50','bob')['papers']] == [ids[0]]
        path='/paper/api/library?compact=1&rows_only=1&favorite=1&limit=50&year=2026&analysis=ready'
        assert [r['id'] for r in get(path)['papers']] == [ids[3]]
        assert [r['id'] for r in get(path,'bob')['papers']] == [ids[0]]
        with pytest.raises(urllib.error.HTTPError) as error:get('/paper/api/recent-reading?limit=50',actor=None)
        assert error.value.code==401
        with pytest.raises(urllib.error.HTTPError) as error:get('/paper/api/recent-reading?actor=bob')
        assert error.value.code==400
    finally:
        server.shutdown();server.server_close();thread.join(timeout=3)
