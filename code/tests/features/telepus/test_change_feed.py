"""Commit order, resume boundaries and migration invariants of durable change feeds."""
import psycopg
from psycopg import sql
from management_common.portal.database import portal_database_url
from management_common.state import changes


def test_late_commit_overwrite_rollback_and_expiry(isolated_portal_case):
    dsn = portal_database_url()
    with psycopg.connect(dsn) as setup:
        changes.install(setup)
        setup.execute(sql.SQL("CREATE TABLE {}(id text PRIMARY KEY, v int)").format(changes.qualified("source")))
        from management_common.state.stream_sources import keyed
        for ddl in changes.source_ddl(changes.schema(), keyed("test", "portal_changes.source", "id")):
            setup.execute(ddl)
    table = changes.qualified("source")
    with psycopg.connect(dsn) as slow, psycopg.connect(dsn) as fast:
        slow.execute(sql.SQL("INSERT INTO {} VALUES ('late',1)").format(table))
        fast.execute(sql.SQL("INSERT INTO {} VALUES ('first',2)").format(table))
        fast.commit()
        first = changes.page(fast,"test",after=0)
        assert [key for key,_,_ in first.items] == ["first"]
        slow.commit()
        assert [key for key,_,_ in changes.page(fast,"test",after=first.cursor).items] == ["late"]
        slow.execute(sql.SQL("UPDATE {} SET v=3").format(table))
        slow.rollback()
        assert changes.page(fast,"test").head == changes.page(fast,"test",after=first.cursor).cursor
        slow.execute(sql.SQL("DELETE FROM {} WHERE id='late'").format(table))
        slow.commit()
        deleted = changes.page(fast,"test",after=first.cursor)
        assert deleted.items == [("late",False,deleted.cursor)]
        fast.execute(sql.SQL("UPDATE {} SET changed_at=now()-interval '8 days' WHERE NOT present").format(
            changes.qualified("changes")))
        changes.prune(fast)
        assert changes.page(fast,"test",after=first.cursor).reset
        assert not changes.page(fast,"test",after=deleted.cursor).reset


        fast.execute(sql.SQL("UPDATE {} SET id='changed' WHERE id='first'").format(table))
        fast.commit()
        renamed = changes.page(fast, "test", after=deleted.cursor)
        assert [(key, present) for key, present, _ in renamed.items] == [("first",False), ("changed",True)]
