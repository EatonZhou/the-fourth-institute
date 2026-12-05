"""Exercise the history equality checks on transaction-local PostgreSQL fixtures."""

import os

import psycopg
import pytest
from scripts.migrations import state_cutover_history as history


@pytest.fixture
def db():
    with psycopg.connect(os.environ["PORTAL_POSTGRES_TEST_DSN"]) as conn:
        yield conn
        conn.rollback()


def test_stable_fields_and_order_survive_new_columns(db, monkeypatch):
    name = "pg_temp.events"
    monkeypatch.setitem(history.LOGICAL, name, ("resident", "cursor"))
    db.execute("""CREATE TEMP TABLE events(resident text, cursor int, body jsonb, predecessor int,
        PRIMARY KEY(resident,cursor));
        INSERT INTO events VALUES('archived',3,'{"message":"a"}',NULL),('archived',9,'{"message":"b"}',3)""")
    history._capture(db.cursor(), name)
    db.execute("ALTER TABLE events ADD permission_hint text")
    history._compare(db.cursor(), name)
    for edit in (
        """UPDATE events SET body='{"message":"changed"}' WHERE cursor=3""",
        "UPDATE events SET cursor=4 WHERE cursor=3",
        "UPDATE events SET predecessor=NULL WHERE cursor=9",
        "DELETE FROM events WHERE cursor=3",
        "INSERT INTO events VALUES('archived',12,'{}',9,NULL)",
    ):
        with db.transaction(force_rollback=True):
            db.execute(edit)
            with pytest.raises(RuntimeError, match="Permanent history differs"):
                history._compare(db.cursor(), name)
    history._compare(db.cursor(), name)


@pytest.mark.parametrize(
    "edit",
    [
        "UPDATE members SET ordinal=3 WHERE ordinal=1",
        "UPDATE members SET item=11 WHERE ordinal=2",
        "UPDATE members SET body=decode('0200','hex') WHERE ordinal=1",
        "TRUNCATE members",
        "ALTER TABLE members RENAME COLUMN body TO lost_body",
    ],
)
def test_block_and_snapshot_chain_guard(db, monkeypatch, edit):
    name = "pg_temp.members"
    monkeypatch.setattr(history, "IMMUTABLE", (name,))
    db.execute("""CREATE TEMP TABLE members(block bigint, ordinal int, item bigint, body bytea);
        INSERT INTO members VALUES(9,1,10,decode('0100','hex')),(9,2,20,NULL);
        CREATE TEMP TABLE ph_heap(relation text, descriptor jsonb)""")
    history._capture(db.cursor(), name)
    history._compare(db.cursor(), name)
    with db.transaction(force_rollback=True):
        db.execute(edit)
        with pytest.raises(RuntimeError, match="Permanent"):
            history._compare(db.cursor(), name)
    history._compare(db.cursor(), name)


def test_autocommit_cannot_split_the_proof(db):
    db.autocommit = True
    for action in (history.capture, history.compare):
        with pytest.raises(ValueError, match="outer transaction"):
            action(db)
    db.autocommit = False
