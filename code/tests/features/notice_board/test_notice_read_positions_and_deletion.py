"""Integration checks specific to the shared notice read/mention cutover."""
from dataclasses import replace

import psycopg

from management_common.runtime_configuration import configuration, using_configuration
from management_common.state import deletions, reads
from management_portal.features.notice_board import backend, store
from tests.core.management_common.postgres_test_database import start_disposable_cluster


def test_notice_shared_positions_stream_and_deletion(monkeypatch):
    dsn = start_disposable_cluster()
    with using_configuration(replace(configuration(), database_url=dsn, database_namespace="",
                                     notifications_enabled=False)):
        with psycopg.connect(dsn) as conn:
            conn.execute("CREATE SCHEMA resource_registry")
            deletions.initialize(conn)
        from management_portal.permission_system.engine.store import Store
        Store().install()
        reads.install()
        store.install()
        monkeypatch.setattr(backend.NoticeBoardBackend, "_sync_permissions", staticmethod(lambda *a, **kw: None))
        board = backend.NoticeBoardBackend()
        post_id = board.create_post("Alice", "Review", "Please check @Bob", "bug")["post"]["post_id"]
        key = backend.mailbox_key(post_id)
        board.add_reply("Alice", post_id, "@Bob again")
        board.mark_post_read("BOB", post_id, 2)
        assert board.mark_post_unread("Bob", post_id)["read_revision"] == 1
        with psycopg.connect(dsn) as conn:
            assert conn.execute("""SELECT actor,read_position,alert_position FROM portal_ui.conversation_states
                                   WHERE actor='bob' AND conversation_key=%s""", (key,)).fetchall() == [("bob", 1, 2)]
            assert conn.execute("""SELECT present FROM portal_changes.changes
                                   WHERE stream='mailbox' AND scope='bob' AND key=%s""", (key,)).fetchone() == (True,)
        board.delete_post("Alice", post_id)
        board.delete_post("Alice", post_id)
        with psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT actor FROM portal_ui.conversation_states WHERE conversation_key=%s", (key,)).fetchall() == []
            assert conn.execute("SELECT deleted_by FROM resource_registry.deleted_identities WHERE resource_id=%s",
                                (post_id,)).fetchall() == [("Alice",)]
            assert conn.execute("""SELECT present FROM portal_changes.changes
                                   WHERE stream='mailbox' AND scope='bob' AND key=%s""", (key,)).fetchone() == (False,)
