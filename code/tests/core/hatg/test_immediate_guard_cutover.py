"""Physical legacy partitions to single-read receipts in one PostgreSQL transaction."""
from datetime import timedelta
from hashlib import sha256

import psycopg
from psycopg import sql
import pytest

from management_common.portal.database import portal_database, portal_database_url
from management_portal.execution import isa
from management_portal.hatg import kernel, receipt_schema
from management_portal.hatg.contracts import InstructionCall, InstructionContext, InstructionError
from management_portal.hatg.store import ExecutionStore
from scripts.migrations import state_cutover_guards as guards, state_cutover_identity as identity

pytestmark = pytest.mark.isolated_storage_shape
NAME = "UpdateProviderAccount"
KEY = "review-once"


def digest(caller, instruction, key):
    # The historical producer's on-disk encoding, independent of the new reader.
    return sha256("\x1f".join([caller, instruction, key]).encode("utf-8")).hexdigest()


def owner_key(owner):
    return "web-only" if owner == "web" else KEY


def rel(schema, name):
    return sql.Identifier(schema, name)


@pytest.fixture
def frozen():
    dbs = {owner: portal_database(schema=schema) for owner, schema in receipt_schema.SERVICE_SCHEMAS.items()}
    for db in dbs.values():
        ExecutionStore(db).install()
    parent_schema = guards._parent(guards.TABLE).split(".")[0]
    legacy = rel(parent_schema, guards.RETRY_GUARDS)
    clock = rel(parent_schema, guards.CLOCK)
    fn = rel(parent_schema, guards.READER_GUARD)
    with psycopg.connect(portal_database_url(), autocommit=True) as conn:
        with conn.transaction():
            for owner, db in dbs.items():
                receipt_schema._install_partition(conn, parent_schema, db.schema, owner, guards.RETRY_GUARDS,
                    "request_digest", "request_digest text NOT NULL,expired_at timestamptz NOT NULL")
                conn.execute(sql.SQL("CREATE VIEW {} AS SELECT request_digest,expired_at FROM {}").format(
                    rel(db.schema, guards.STAGE_VIEW), rel(db.schema, guards.RETRY_GUARDS)))
            now, = conn.execute("SELECT transaction_timestamp()").fetchone()
            stamp = now - timedelta(hours=97, microseconds=17)
            for owner in dbs:
                conn.execute(sql.SQL("INSERT INTO {} VALUES(%s,%s,%s),(%s,%s,%s)").format(legacy),
                             (digest("alice", NAME, owner_key(owner)), stamp, owner,
                              digest("alice", NAME, "lapsed"), now - timedelta(hours=169), owner))
            conn.execute(sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} CHECK(false) NOT VALID").format(
                legacy, sql.Identifier(guards.FROZEN)))
            conn.execute(sql.SQL("CREATE VIEW {} AS SELECT {}::timestamptz AS started_at FROM "
                                 "(SELECT count(*) FROM {} WHERE false) q").format(clock, sql.Literal(now), legacy))
            conn.execute(sql.SQL("CREATE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql AS "
                                 "$$ BEGIN RAISE EXCEPTION 'old writer'; END $$").format(fn))
            conn.execute(sql.SQL("CREATE TRIGGER {} BEFORE INSERT ON {} FOR EACH ROW "
                                 "WHEN (NEW.status='executing' AND NEW.request_key<>'' AND "
                                 "current_setting('portal.hatg_guard_reader',true) IS DISTINCT FROM 'dual_v1') "
                                 "EXECUTE FUNCTION {}()").format(sql.Identifier(guards.READER_GUARD),
                                     rel(parent_schema, guards.TABLE), fn))
        yield conn, dbs, stamp
    for db in dbs.values():
        db.close()


def transfer(conn):
    with conn.cursor() as cur:
        return identity._receipts(cur)


def test_immediate_transfer_and_real_kernel_retry(frozen, monkeypatch):
    conn, dbs, stamp = frozen
    owner = dbs["execution"]
    table = rel(owner.schema, guards.TABLE)
    old = guards.status(conn)
    assert old["may_retire"] and old["unexpired_legacy_by_owner"] == dict.fromkeys(dbs, 1)
    # A matching destination must keep its original instruction ID.
    key_digest = digest("alice", NAME, KEY)
    conn.execute(sql.SQL("""INSERT INTO {} (instruction_id,caller,instruction,request_key,status,created_at,updated_at,
        scope_kind,scope_id,entry,fingerprint,references_json,error_json)
        VALUES('existing-id','','',%s,'expired',%s,%s,'','','','','null','null')""").format(table),
        (key_digest, stamp, stamp))
    with conn.transaction(force_rollback=True):
        assert transfer(conn)["inserted_receipt_fences"] == 3
    assert guards.status(conn)["may_retire"]
    with conn.transaction():
        result = transfer(conn)
        assert result["verified_fences_by_owner"] == dict.fromkeys(dbs, 1)
        assert transfer(conn) is None
    assert conn.execute("SELECT to_regclass(%s)", (guards._parent(guards.RETRY_GUARDS),)).fetchone() == (None,)
    for service_name, db in dbs.items():
        key = owner_key(service_name)
        assert conn.execute("SELECT to_regclass(%s)", (db.schema + "." + guards.RETRY_GUARDS,)).fetchone() == (None,)
        store = ExecutionStore(db)
        with pytest.raises(InstructionError) as failure:
            store.begin(instruction_id="retry-never-reserved", call=InstructionCall(NAME, {}, idempotency_key=key),
                        caller="alice", entry="web", scope=("caller", "alice"), now=stamp.isoformat())
        assert failure.value.code == "instruction.conflict"
        assert failure.value.to_dict()["details"]["reason"] == "idempotency_window_expired"
        with db.read() as c:
            rows = c.execute("SELECT request_key,updated_at FROM instruction_executions WHERE status='expired'").fetchall()
            assert [tuple(row) for row in rows] == [(digest("alice", NAME, key), stamp)]
    # Web owns a different digest. Identical caller, instruction and key in
    # the other three owners must not fence a fresh Web reservation.
    _, replay = ExecutionStore(dbs["web"]).begin(
        instruction_id="web-fresh", call=InstructionCall(NAME, {}, idempotency_key=KEY),
        caller="alice", entry="web", scope=("caller", "alice"), now=stamp.isoformat(),
    )
    assert not replay
    assert conn.execute(sql.SQL("SELECT instruction_id FROM {} WHERE request_key=%s").format(table),
                        (key_digest,)).fetchone() == ("existing-id",)
    calls = []
    binding = isa.binding()
    binding.handlers = {**binding.handlers, NAME: lambda inv: calls.append(inv.instruction_id) or {}}
    store = ExecutionStore(owner)
    service = kernel.InstructionKernel(binding, store=store, authorize=lambda *_: None)
    when = stamp + timedelta(hours=168)
    monkeypatch.setattr(kernel, "now_iso", lambda: when.isoformat())

    def request(actor="alice", key=KEY, concurrency=2):
        return service.execute(InstructionCall(NAME, {"account_id": "acct", "max_concurrency": concurrency,
                                                     "dispatch_interval_min_seconds": 1, "dispatch_interval_max_seconds": 5},
                                               idempotency_key=key), InstructionContext(actor, "web"))

    assert store.get("existing-id") is None
    assert store.find_instruction_id(caller="", instruction="", request_key=key_digest) == ""
    for concurrency in (2, 3):
        response = request(concurrency=concurrency)
        assert response.error and response.error.get("details", {}).get("reason") == "idempotency_window_expired", response
    assert not calls
    assert request(actor="bob").status == request(key="lapsed").status == "committed"
    when += timedelta(microseconds=1)
    first = request()
    assert first.status == "committed" and not first.replayed
    assert request().replayed and len(calls) == 3


def test_gate_rechecks_freeze_dependencies_and_key_proof(frozen, monkeypatch):
    conn, dbs, stamp = frozen
    old = sql.Identifier(*guards._parent(guards.RETRY_GUARDS).split("."))
    with conn.transaction(force_rollback=True):
        conn.execute(sql.SQL("DROP VIEW {}").format(sql.Identifier(*guards._parent(guards.CLOCK).split("."))))
        status = guards.status(conn)
        assert status["started_at"] is None and status["may_retire"]
        conn.execute(sql.SQL("DROP VIEW {}").format(rel(dbs["society"].schema, guards.STAGE_VIEW)))
        status = guards.status(conn)
        assert not status["dual_read_new_guard_by_owner"]["society"] and not status["may_retire"]
    with conn.transaction(force_rollback=True):
        conn.execute(sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(old, sql.Identifier(guards.FROZEN)))
        assert not guards.status(conn)["may_retire"]
    with conn.transaction(force_rollback=True):
        conn.execute(sql.SQL("CREATE TEMP VIEW external_guard_reader AS SELECT * FROM {}").format(old))
        assert guards.status(conn)["unresolved_edges"]
        with pytest.raises(RuntimeError, match="gate closed"):
            transfer(conn)
    table = rel(dbs["resource"].schema, guards.TABLE)
    with conn.transaction(force_rollback=True):
        conn.execute(sql.SQL("""INSERT INTO {} (instruction_id,caller,instruction,request_key,status,created_at,
            updated_at,scope_kind,scope_id,entry,fingerprint,references_json,error_json)
            VALUES ('conflict','','',%s,'expired',now(),now(),'','','','','null','null')""").format(table),
            (digest("alice", NAME, KEY),))
        assert not guards.status(conn)["may_retire"]
        with pytest.raises(RuntimeError, match="inconsistent receipt fence"):
            transfer(conn)
    with conn.transaction(force_rollback=True):
        conn.execute("CREATE FUNCTION pg_temp.ignore_fence() RETURNS trigger LANGUAGE plpgsql AS "
                     "$$ BEGIN RETURN NULL; END $$")
        conn.execute(sql.SQL("CREATE TRIGGER skip_fence BEFORE INSERT ON {} FOR EACH ROW "
                             "WHEN (NEW.status='expired') EXECUTE FUNCTION pg_temp.ignore_fence()").format(table))
        assert not guards.status(conn)["may_retire"]
        assert guards.status(conn)["unreviewed_receipt_insert_hooks"]
        # Fault injection exercises the independent post-insert proof even if
        # preflight missed a trigger that suppressed one owner's inserts.
        monkeypatch.setattr(guards, "_unexpected_insert_hooks", lambda cur: [])
        with pytest.raises(ValueError, match="Unverified legacy receipt fence"):
            with conn.transaction():
                transfer(conn)
        assert guards.status(conn)["unexpired_legacy_by_owner"] == dict.fromkeys(dbs, 1)


def test_reusing_stale_digest_checks_for_an_existing_live_receipt(frozen):
    conn, dbs, _ = frozen
    with conn.transaction():
        transfer(conn)
    store = ExecutionStore(dbs["execution"])
    now, = conn.execute("SELECT clock_timestamp()").fetchone()
    call = InstructionCall(NAME, {"account_id": "acct"}, idempotency_key="recent-call")

    def reserve(ident):
        return store.begin(instruction_id=ident, call=call, caller="alice", entry="web",
                           scope=("caller", "alice"), now=now.isoformat())

    first, replay = reserve("existing-call")
    assert not replay
    store.finish(first["instruction_id"], status="committed", now=now.isoformat(), result={})
    with store.database.transaction() as c:
        c.execute("""INSERT INTO instruction_executions(instruction_id,caller,instruction,request_key,
            status,created_at,updated_at,scope_kind,scope_id,entry,fingerprint,references_json,error_json)
            VALUES ('old-fence','','',%s,'expired',%s,%s,'','','','','null','null')""",
            (digest("alice", NAME, "recent-call"), now - timedelta(days=10), now - timedelta(days=10)))
    receipt, replay = reserve("would-duplicate")
    assert replay and receipt["instruction_id"] == first["instruction_id"]
    assert store.get("would-duplicate") is None
