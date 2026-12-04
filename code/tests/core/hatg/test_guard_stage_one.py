"""First release of the seven-day guard transition, using the four real owner partitions."""
from datetime import datetime, timedelta
import json
import uuid

import psycopg
import pytest
from psycopg import sql

from management_common.portal.database import portal_database, portal_database_url
from management_portal.hatg import store as receipts
from management_portal.hatg.contracts import InstructionError
from management_portal.hatg.receipt_schema import RETRY_GUARDS, SERVICE_SCHEMAS, TABLE
from scripts.migrations import guard_stage_one as stage
from tests.core.hatg.test_instruction_retention import begin, call, completed, AFTER


def _expired(store, key, now):
    with pytest.raises(InstructionError) as exc:
        begin(store, key, now=now)
    assert exc.value.to_dict()["details"]["reason"] == "idempotency_window_expired"


@pytest.mark.isolated_storage_shape
def test_transition_from_legacy_guards_on_all_four_owners(record_property):
    owners = {k: receipts.ExecutionStore(portal_database(schema=s)) for k, s in SERVICE_SCHEMAS.items()}
    key = uuid.uuid4().hex
    with psycopg.connect(portal_database_url(), autocommit=True) as conn:
        for store in owners.values():
            store.install()
            completed(store, key)
            assert store.prune(now=AFTER) >= 1
            _expired(store, key, AFTER)
        legacy_leaf = sql.Identifier(next(iter(stage._owners().values())), RETRY_GUARDS)
        conn.execute(sql.SQL("INSERT INTO {}(request_digest,expired_at) VALUES ('boundary-proof',now())").format(legacy_leaf))
        assert not stage.status(conn)["may_retire"]
        with pytest.raises(RuntimeError, match="before recording"):
            with conn.transaction():
                stage.enable(conn)
                stage.record_start(conn)
        assert not any(stage.status(conn)["dual_read_new_guard_by_owner"].values())
        with conn.transaction():
            stage.enable(conn)
        with conn.transaction():
            stage.record_start(conn)
        before = stage.status(conn)
        record_property("activation_evidence", json.dumps(before, default=str))
        record_property("server_version", conn.execute("SHOW server_version").fetchone()[0])
        assert all(before["dual_read_new_guard_by_owner"].values()) and before["legacy_inserts_closed"]
        assert before["earliest_retirement"] - before["started_at"] == timedelta(hours=168)
        with conn.transaction():
            stage.enable(conn)
        with conn.transaction():
            stage.record_start(conn)
        assert stage.status(conn)["started_at"] == before["started_at"]
        parent = sql.Identifier(*stage._parent(RETRY_GUARDS).split("."))
        with pytest.raises(psycopg.errors.DependentObjectsStillExist):
            conn.execute(sql.SQL("DROP TABLE {}").format(parent))
        with pytest.raises(RuntimeError, match="gate closed"):
            with conn.transaction():
                stage.retire(conn)
        for store in owners.values():
            store.install()
            store = receipts.ExecutionStore(store.database)
            with store.database.read() as c:
                row = c.execute("SELECT expired_at FROM instruction_retry_guards WHERE request_digest=%s",
                                (receipts._request_digest("alice", call(key).instruction, key),)).fetchone()
                assert row[0] == datetime.fromisoformat(AFTER)
            _expired(store, key, AFTER)
            other = key + "-new"
            original = completed(store, other)
            held = completed(store, key + "-held", recovery_key="effect:guard-test")
            assert store.prune(now=AFTER) >= 1
            assert store.get(held)["status"] == "committed"
            assert store.get(original) is None
            assert not store.find_instruction_id(caller="alice", instruction=call(other).instruction, request_key=other)
            store.finish(original, status="committed", now=AFTER, result={"status":"old"})
            with store.database.read() as c:
                row = c.execute("SELECT request_key, caller, references_json, error_json FROM instruction_executions "
                                "WHERE instruction_id=%s AND status='expired'", (original,)).fetchone()
                assert tuple(row) == (receipts._request_digest("alice", call(other).instruction, other), "", None, None)
                assert not c.execute("SELECT 1 FROM instruction_retry_guards WHERE request_digest=%s", (row[0],)).fetchone()
            with pytest.raises(psycopg.errors.CheckViolation):
                with store.database.transaction() as c:
                    c.execute("INSERT INTO instruction_retry_guards(request_digest,expired_at) VALUES ('old-writer',now())")
            # The old binary never sets the transaction-local dual-reader tag.
            with pytest.raises(psycopg.errors.RaiseException, match="requires the stage-one"):
                with store.database.transaction() as c:
                    c.execute("INSERT INTO instruction_executions "
                              "(instruction_id,instruction,scope_kind,scope_id,caller,entry,request_key,fingerprint,"
                              "status,created_at,updated_at,references_json,error_json) VALUES "
                              "('old-writer','UpdateProviderAccount','caller','alice','alice','web',%s,'x',"
                              "'executing',now(),now(),'null','null')", (other,))
            for offset in range(8):
                t = (datetime.fromisoformat(AFTER) + timedelta(days=offset)).isoformat()
                _expired(store, other, t)
                _expired(store, key, t)
            later = (datetime.fromisoformat(t) + timedelta(microseconds=1)).isoformat()
            for k in (other, key):
                assert not begin(store, k, now=later)[1]
            store._next_long_lived = 0
            store.prune(now="2026-11-01T00:00:01Z")
            store.prune(now="2026-11-01T00:00:02Z")
            assert store.get(held) is None
            _expired(store, key + "-held", "2026-11-01T00:00:03Z")

        # Exercise the later gate on synthetic database time, entirely inside a
        # rollback. Never backdate the release clock or alter a production row.
        with conn.transaction(force_rollback=True):
            clock = sql.Identifier(*stage._parent(stage.CLOCK).split("."))
            conn.execute(sql.SQL("CREATE OR REPLACE VIEW {} AS SELECT "
                                 "(statement_timestamp()-interval '169 hours') AS started_at "
                                 "FROM (SELECT count(*) FROM {} WHERE false) AS dep").format(clock, parent))
            # The synthetic October keys can be future-dated on an earlier test host.
            assert not stage.status(conn)["may_retire"]
            assert sum(stage.status(conn)["unexpired_legacy_by_owner"].values()) >= 1
            conn.execute(sql.SQL("DELETE FROM {}").format(parent))
            assert stage.status(conn)["may_retire"]
            # Unknown views have to be resolved independently.
            conn.execute(sql.SQL("CREATE TEMP VIEW stage_hold AS SELECT * FROM {}").format(parent))
            assert stage.status(conn)["unresolved_edges"]
            conn.execute("DROP VIEW stage_hold")
            with conn.transaction(force_rollback=True):
                conn.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(next(iter(stage._owners().values())))))
                conn.execute(sql.SQL("CREATE TABLE guard_fk (digest text REFERENCES {}(request_digest))").format(legacy_leaf))
                conn.execute(sql.SQL("CREATE FUNCTION guards_exist() RETURNS bool LANGUAGE plpgsql AS "
                                     "$fn$ BEGIN RETURN EXISTS(SELECT FROM {}); END $fn$").format(parent))
                conn.execute("CREATE FUNCTION check_guard() RETURNS trigger LANGUAGE plpgsql AS "
                             "$fn$ BEGIN PERFORM guards_exist(); RETURN NEW; END $fn$")
                conn.execute("CREATE TRIGGER indirect_guard BEFORE INSERT ON guard_fk "
                             "FOR EACH ROW EXECUTE FUNCTION check_guard()")
                edges = stage.status(conn)["unresolved_edges"]
                assert any(edge[0] == "foreign key" for edge in edges)
                assert any(edge[0] == "trigger" and edge[2] == "indirect_guard" for edge in edges)
                assert not stage.status(conn)["may_retire"]

            stage.retire(conn)
            assert conn.execute("SELECT to_regclass(%s)", (stage._parent(RETRY_GUARDS),)).fetchone() == (None,)
        assert stage.status(conn)["started_at"] == before["started_at"]
