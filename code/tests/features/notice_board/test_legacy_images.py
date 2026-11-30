"""Retained URL and selected post/reply closure on real PostgreSQL."""
import base64,json
import pytest
from management_portal.features.notice_board import legacy_images as images
from management_portal.features.notice_board import store
from management_portal.features.notice_board.backend import NoticeBoardBackend
from management_portal.distribution.database import read_snapshot

A='notice_image_0123456789abcdef.png'
B='notice_image_fedcba9876543210.jpg'
C='notice_image_1111111111111111.gif'

def url(image):return '/api/notice-board/image?image_id='+image

def seed():
    store.install()
    with store.database().transaction() as c:
        for i,image in enumerate([A,B,C]):
            c.execute('INSERT INTO legacy_images VALUES(%s,%s,%s::jsonb)',(image,100+i,json.dumps({'data_base64':base64.b64encode(b'fixture'+bytes([i])).decode(),'unknown':{'empty':None,'flag':False}})))
        c.execute('INSERT INTO legacy_image_revision VALUES(1,112)')
        c.execute('INSERT INTO posts(post_id,content) VALUES(%s,%s),(%s,%s)',('notice_post_selected','![a]('+url(A)+')','notice_post_private','![private]('+url(C)+')'))
        c.execute('INSERT INTO replies(reply_id,post_id,position,content) VALUES(%s,%s,0,%s)',('reply_x','notice_post_selected','![b][ref]\n\n[ref]: '+url(B)))

def test_reference_parser():
    text='![a]('+url(A).replace('image_id','image%5Fid')+')\n<img src="'+url(B)+'&amp;unused=1">'
    text+='\n`![private]('+url(C)+')`\n```\n![code]('+url(C)+')\n```\n![external](https://example.org'+url(C)+')'
    assert images.references(text)=={A,B}

def test_reader_closure_and_missing_are_not_broadened():
    seed();b=NoticeBoardBackend()
    assert b.resolve_image('reader',A)==(b'fixture\x00','image/png')
    with pytest.raises(PermissionError):b.resolve_image('',A)
    with pytest.raises(ValueError):b.resolve_image('reader','../'+A)
    with pytest.raises(FileNotFoundError):b.resolve_image('reader','notice_image_2222222222222222.png')
    with read_snapshot() as source:
        from management_portal.distribution.selection import _ExportScope

        scope = _ExportScope.__new__(_ExportScope)
        scope.source, scope.ids = source, {'notice_post_selected'}
        scope.rows, scope.index, scope.projects = {}, {}, set()
        scope._collect_registry()
        rows = scope.rows
        assert {r['image_id'] for r in rows['portal_notice','legacy_images']}=={A,B}
        assert rows['portal_notice','legacy_images'][0]['document_json']['unknown']['flag'] is False
        assert not images.selected_rows(source,set())['portal_notice','legacy_images']
    with store.database().transaction() as c:c.execute('DELETE FROM legacy_images WHERE image_id=%s',(B,))
    with read_snapshot() as source:
        with pytest.raises(ValueError,match='unavailable retained image'):images.selected_rows(source,{'notice_post_selected'})


def test_installed_feature_restores_historical_images_in_caller_transaction():
    from management_common.feature_contributions import contributions
    from management_common.portal.database import portal_database
    from psycopg import sql

    store.install()
    restore = dict(contributions('distribution.restore_resources'))['notice_board']
    assert dict(contributions('distribution.resource_rows'))['notice_board'] is images.selected_rows
    db = portal_database(schema='resource_registry')
    with db.transaction() as c:
        # The offline installer supplies the physical Resource schema explicitly.
        c.execute('CREATE TEMP TABLE registry_documents(collection text, document_id text, revision bigint, document_json jsonb)')
        c.execute('CREATE TEMP TABLE registry_collections(collection text, revision bigint)')
        schema = c.execute('SELECT pg_my_temp_schema()::regnamespace::text').fetchone()[0]
        owner = sql.Identifier(store.database().database.schema).as_string(c.raw)
        c.execute("INSERT INTO pg_temp.registry_documents VALUES ('notice_board_image', %s, 8, %s::jsonb)",
                  (A, json.dumps({'extra': [None, False]})))
        c.execute("INSERT INTO pg_temp.registry_collections VALUES ('notice_board_image', 19)")
        restore(c, schema)
        assert c.execute(f"SELECT revision, document_json FROM {owner}.legacy_images WHERE image_id=%s", (A,)).fetchone()[1] == {'extra': [None, False]}
        assert c.execute(f"SELECT revision FROM {owner}.legacy_image_revision").fetchone()[0] == 19
        assert c.execute("SELECT COUNT(*) FROM pg_temp.registry_documents").fetchone()[0] == 0
        restore(c, schema)
        c.execute(f"INSERT INTO pg_temp.registry_documents SELECT 'notice_board_image',image_id,revision,document_json FROM {owner}.legacy_images")
        c.execute("INSERT INTO pg_temp.registry_collections VALUES ('notice_board_image', 20)")
        with pytest.raises(ValueError, match='copies disagree'):
            restore(c, schema)
        assert c.execute("SELECT COUNT(*) FROM pg_temp.registry_documents").fetchone()[0] == 1
        c.execute("UPDATE pg_temp.registry_collections SET revision=19")
        restore(c, schema)
        assert c.execute("SELECT COUNT(*) FROM pg_temp.registry_collections").fetchone()[0] == 0
