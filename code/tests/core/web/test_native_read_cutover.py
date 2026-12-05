"""Shared read positions, digests and mailbox alerts."""
import psycopg
from psycopg.rows import dict_row

from management_common.portal.database import _database_schema
from management_common.state import reads
from tests.support.feature_storage_installation_support import configured, runtime  # noqa: F401


def test_history_mailbox_and_domain_maps(configured):
    ui = _database_schema("portal_ui")
    with psycopg.connect(configured.database_url, row_factory=dict_row) as db:
        db.execute(f"CREATE SCHEMA {ui}")
        db.execute(f"SET LOCAL search_path TO {ui},pg_catalog")
        db.execute(reads.DDL)
        reads.set_position(db, "Alice", "notification:L:event:3", 8)
        reads.merge_data(db,"@Alice","wall:P",{"seen":{"a":"a0"},"reviewed":{"a":"a0"}})
        reads.set_entry(db,"alice","wall:P","seen","b","b1")
        reads.set_entry(db,"Alice","wall:P","seen","a",None)
        assert reads.read_data(db,"ALICE","wall:P")=={"seen":{"b":"b1"},"reviewed":{"a":"a0"}}
        reads.alert(db, ["alice"], "resident:new", "message")
        reads.alert(db, ["alice"], "notice-board:p", "post:1", position=3)
        reads.set_position(db, "alice", "notice-board:p", 3)
        assert not reads.alert(db, ["alice"], "notice-board:p", "old", position=2)
    page = reads.mailbox_state("ALICE", ["notification:L:event:3"])
    assert set(page["rows"]) == {"resident:new","notification:L:event:3"}
    assert page["rows"]["resident:new"]["unread"]
