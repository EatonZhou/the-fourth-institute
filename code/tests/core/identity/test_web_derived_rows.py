"""Web deletion routes and offline migration against the isolated owner schemas."""
from copy import deepcopy

import psycopg
import pytest

from management_common.portal.database import portal_database_url
from management_common.state.deletions import cleanup_routes
from management_common.state.registry import physical_name
from scripts.migrations import web_derived_rows as migration
from management_common.state.registry import declarations


def test_review_and_cleanup():
    rid = "resident_1234abcddcba"
    other = "resident_2222abcd2222"
    aid = "article_343434343434"
    objects = [{"kind": "resident", "resource_id": rid}, {"kind": "article", "resource_id": aid}]
    def connect():
        return psycopg.connect(portal_database_url())
    avatars = physical_name(migration.AVATARS)
    associations = physical_name("portal_ui.associations")
    favorites = physical_name("portal_ui.favorites")
    markers = physical_name(migration.MARKERS)
    chats = physical_name("telepus.chat_state")
    requests = physical_name("workbenches.role_requests")
    lid = "lineage_aaaa0000bbbb"
    with connect() as c:
        for obj in [*objects, {"kind": "lineage", "resource_id": lid}]:
            c.execute(f"INSERT INTO {markers}(kind,resource_id,cause) VALUES (%s,%s,'fixture')",
                      (obj["kind"], obj["resource_id"]))
        c.execute(f"ALTER TABLE {avatars} DROP CONSTRAINT avatars_kind_check, DROP CONSTRAINT avatars_check,"
                  " ADD CONSTRAINT avatars_kind_check CHECK(kind IN ('deleted','sprite','upload')),"
                  " ADD CONSTRAINT avatars_check CHECK(kind IN ('deleted','sprite','upload'))")
        c.execute(f"INSERT INTO {avatars}(subject_kind,subject,kind,sprite_index) VALUES "
                  "('resident',%s,'sprite',2),('resident',%s,'sprite',3),('user','retired','deleted',null)", (rid, other))
        c.execute(f"INSERT INTO {associations} VALUES('u','resident-invocations','a',jsonb_build_object('resident_id',%s::text),now())",(rid,))
        c.execute(f"INSERT INTO {favorites} VALUES ('u','resource',%s,0),('u','resource',%s,1)", (aid+'/file/a',other))
        c.execute(f"INSERT INTO {requests} VALUES ('w',%s,'s','u','{{}}')",(lid,))
        c.execute(f"INSERT INTO {chats}(chat_id,portal_actor,watch_resident_id,watch_cursor,created_at,updated_at) "
                  "VALUES ('chat','u',%s,6,now(),now())",(rid,))
    with connect() as c:
        manifest = migration.migrate(c)
    wrong = deepcopy(manifest)
    wrong["identity"][0] += "_other"
    with pytest.raises(ValueError, match="differs"), connect() as c:
        migration.migrate(c, wrong)
    with connect() as c:
        c.execute(f"UPDATE {avatars} SET sprite_index=7 WHERE subject=%s",(rid,))
    with pytest.raises(ValueError, match="differs"), connect() as c:
        migration.migrate(c, manifest)
    with connect() as c:
        manifest = migration.migrate(c)
    with connect() as c:
        migration.migrate(c, manifest)
        c.rollback()
    with connect() as c:
        assert migration.migrate(c) == manifest
    with connect() as c:
        result = migration.migrate(c, manifest)
        assert all(n == 0 for n, _ in result["rows"].values())
    with connect() as c:
        assert migration.migrate(c, manifest) == result
    with connect() as c:
        assert c.execute(f"SELECT subject FROM {avatars}").fetchall() == [(other,)]
        assert c.execute(f"SELECT portal_actor,watch_resident_id,watch_cursor FROM {chats} WHERE chat_id='chat'").fetchone() == ('u','',0)
        assert c.execute(f"SELECT target_id FROM {favorites} WHERE actor='u'").fetchall() == [(other,)]
        c.execute(f"INSERT INTO {favorites} VALUES ('u','resource',%s,0)", (aid,))
        c.execute(f"INSERT INTO {requests} VALUES ('w',%s,'s','u','{{}}')",(lid,))
    assert any(entry.references for entry in declarations())
    routes = cleanup_routes()
    for _ in range(2):
        routes['presentation:*'].handler(objects, 'fixture')
        routes['telepus:resident'].handler(objects[:1], 'fixture')
        routes['workbench:lineage'].handler([{'kind':'lineage','resource_id':lid}], 'fixture')
    with connect() as c:
        assert c.execute(f"SELECT count(*) FROM {requests} WHERE lineage_id=%s",(lid,)).fetchone() == (0,)
        assert c.execute(f"SELECT target_id FROM {favorites} WHERE actor='u'").fetchall() == [(other,)]
