"""Expired receipt fences are scoped to their owner, caller, instruction and key."""
from datetime import timedelta
from hashlib import sha256

import psycopg
import pytest

from management_common.portal.database import portal_database, portal_database_url
from management_portal.execution import isa
from management_portal.hatg import kernel, receipt_schema
from management_portal.hatg.contracts import InstructionCall, InstructionContext, InstructionError
from management_portal.hatg.store import ExecutionStore

pytestmark = pytest.mark.isolated_storage_shape
NAME = "UpdateProviderAccount"
KEY = "review-once"


def digest(caller, instruction, key):
    # The historical producer's on-disk encoding, independent of the new reader.
    return sha256("\x1f".join([caller, instruction, key]).encode("utf-8")).hexdigest()


@pytest.fixture
def frozen():
    dbs = {owner: portal_database(schema=schema) for owner, schema in receipt_schema.SERVICE_SCHEMAS.items()}
    for db in dbs.values():
        ExecutionStore(db).install()
    with psycopg.connect(portal_database_url(), autocommit=True) as conn:
        now, = conn.execute("SELECT clock_timestamp()").fetchone()
        stamp = now - timedelta(hours=97)
        for owner, db in dbs.items():
            key = "web-only" if owner == "web" else KEY
            with db.transaction() as c:
                c.execute("""INSERT INTO instruction_executions(instruction_id,caller,instruction,request_key,
                    status,created_at,updated_at,scope_kind,scope_id,entry,fingerprint,references_json,error_json)
                    VALUES ('existing-id','','',%s,'expired',%s,%s,'','','','','null','null')""",
                    (digest("alice", NAME, key), stamp, stamp))
        yield conn, dbs, stamp
    for db in dbs.values():
        db.close()


def test_expired_fence_and_real_kernel_retry(frozen, monkeypatch):
    conn, dbs, stamp = frozen
    owner = dbs["execution"]
    key_digest = digest("alice", NAME, KEY)
    for service_name, db in dbs.items():
        key = "web-only" if service_name == "web" else KEY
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


def test_reusing_stale_digest_checks_for_an_existing_live_receipt(frozen):
    conn, dbs, _ = frozen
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
