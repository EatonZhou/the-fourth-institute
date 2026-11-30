"""Personal repository UI against cookie-authenticated HTTP and isolated PG."""
import os
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from management_portal.features.paper import favorites, recent, search
from management_portal.identity import presentation_store
from management_portal.identity.portal_session_auth import PortalSessionAuthority
from management_portal.resources.resource_index_records import ChangeSet, resource_record
from management_portal.society_service.shared.resource_index_store import IndexStore
from management_portal.web import web_accounts
from tests.support.resource_portal_routes_test_support import _QuietHandler


def test_personal_repository_browser_http_roundtrip(tmp_path, monkeypatch):
    index = IndexStore()
    ids = [f'paper_{i:012x}' for i in range(1, 4)]
    records = tuple(resource_record(resource_id=i, resource_type='paper', adapter='paper',
        title=f'Paper {n}', attributes={'year': '2026', 'venue': 'CoRL', 'session': 'General',
        'has_pdf': False, 'has_analysis': False}) for n, i in enumerate(ids, 1))
    index.apply(ChangeSet(adapter='paper', upserts=records))
    monkeypatch.setattr(search, 'get_resource_service', lambda: index)
    monkeypatch.setattr(recent, 'is_deleted', lambda _: False)
    reads = []
    def readable(paper_id, *, actor):
        reads.append((paper_id, actor))
        return {'resource_id': paper_id}
    monkeypatch.setattr(favorites, 'get_resource_service', lambda: SimpleNamespace(get=readable))
    monkeypatch.setattr('management_portal.society_service.shared.resource_index_store.readable_flags',
                        lambda rows, actor: [True for _ in rows])
    with presentation_store.database().transaction() as db:
        for paper_id in ids:
            db.execute("INSERT INTO associations(actor,namespace,association_key,value_json,updated_at) "
                       "VALUES ('alice',%s,%s,'{}',now())", (recent.NAMESPACE, paper_id))
    favorites.create_archive('alice', 'Legacy')
    favorites.set_favorite('alice', ids[0], True, 'Legacy')
    favorites.set_favorite('alice', ids[0], True)
    with index._connect() as db:
        before = db.execute('SELECT resource_id, record_json::text FROM resource_index_records ORDER BY resource_id').fetchall()
    key = tmp_path / 'sessions'; key.write_bytes(b'synthetic-personal-test-session-key')
    auth = PortalSessionAuthority(key, access_store=SimpleNamespace(is_active=lambda a: True,
        is_configured=lambda a: True, session_version=lambda a: 0))
    monkeypatch.setattr(web_accounts, '_session_authority', lambda: auth)
    monkeypatch.setattr(web_accounts, '_portal_user_allowed', lambda a: a in ('alice', 'bob'))
    fixture = Path(__file__).with_name('javascript') / 'paper_personal_repositories.html'
    class Handler(_QuietHandler):
        def do_GET(self):
            if self.path == '/personal-fixture':
                self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8'); self.end_headers()
                self.wfile.write(fixture.read_bytes()); return
            super().do_GET()
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        result = subprocess.run(['node', str(fixture.with_suffix('.cjs')), f'http://127.0.0.1:{server.server_port}',
            auth.cookie_name, auth.issue('alice', max_age=600), auth.issue('bob', max_age=600)],
            capture_output=True, text=True, timeout=90, env={**os.environ, 'TMPDIR': str(tmp_path)})
        assert result.returncode == 0, result.stdout + result.stderr
        assert favorites.favorite_ids('alice') == [ids[0]], 'repository operations do not change default favorites'
        assert favorites.favorite_ids('alice', 'Legacy') == [ids[0]], 'legacy archives retain their pointers'
        assert favorites.favorite_ids('alice', 'Research') == [], 'moving out removes only the private pointer'
        tree = favorites.archive_tree('alice', 'Research')
        assert [f['name'] for f in tree['folders']] == ['Robotics', 'Planning', 'Experiments']
        assert tree['placements'] == {}
        assert favorites.archives('bob') == [{'name': '', 'saved': False}]
        assert reads and all(actor == 'alice' for _, actor in reads)
        with index._connect() as db:
            assert db.execute('SELECT resource_id, record_json::text FROM resource_index_records ORDER BY resource_id').fetchall() == before
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=3)
