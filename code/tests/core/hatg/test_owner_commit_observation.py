"""Commit evidence, unknown receipts and owner reconciliation on isolated PostgreSQL."""
from unittest.mock import patch

import pytest

from management_common.postgres.commit_observation import external_effect_possible
from management_portal.hatg.owner_outcomes import confirmed
from tests.support.hatg_isa_kernel_test_support import CONTEXT, fake, kernel, scheduler_call  # noqa: F401


@pytest.mark.parametrize("boundary", ["read", "rollback", "commit", "external", "confirmed"])
def test_same_key_after_owner_failure(kernel, boundary):
    call = scheduler_call(idempotency_key="commit-observation")
    store = kernel.store
    calls = []
    def handler(inv):
        calls.append(inv.instruction_id)
        if boundary == "external":
            external_effect_possible()
        else:
            with store.database.transaction() as connection:
                if boundary == "read":
                    connection.execute("SELECT 1")
                else:
                    connection.execute("CREATE TEMP TABLE owner_commit_test(id int) ON COMMIT DROP")
                if boundary in {"rollback", "confirmed"}:
                    confirmed(inv.name, {}, {"account_id": "acct_one"}, connection=connection)
                if boundary == "rollback":
                    raise RuntimeError("owner rolled back")
        raise RuntimeError("owner response lost")
    kernel.binding.handlers[call.instruction] = handler
    first = kernel.execute(call, CONTEXT)
    if boundary in {"read", "rollback"}:
        assert first.error["commit_state"] == "not_committed"
        assert first.error["retryable"]
        assert store.get(first.instruction_id) is None
        return
    assert first.error["commit_state"] == "unknown"
    with patch.object(store.database, "read", wraps=store.database.read) as reads:
        found = kernel.execution_record_for_request(call.instruction, call.idempotency_key, CONTEXT)
    assert reads.call_count == 1
    replay = kernel.execute(call, CONTEXT)
    assert calls == [first.instruction_id]
    if boundary == "confirmed":
        assert replay.result == found["references"] == {"account_id": "acct_one"}
        assert store.get(first.instruction_id)["status"] == "committed"
    else:
        assert replay.error["commit_state"] == found["error"]["commit_state"] == "unknown"


@pytest.mark.parametrize("method", ["connect", "read_current", "atomic"])
def test_physical_transaction_boundaries(kernel, method):
    from management_common.postgres.commit_observation import observe
    from management_common.postgres.database import atomic_transaction
    db = kernel.store.database
    with observe() as evidence:
        if method == "atomic":
            with atomic_transaction(db), db.transaction() as connection:
                connection.execute("CREATE TEMP TABLE observed_write(i int) ON COMMIT DROP")
                assert not evidence.committed
        else:
            with getattr(db, method)() as connection:
                connection.execute("CREATE TEMP TABLE observed_write(i int) ON COMMIT DROP")
        assert evidence.committed and not evidence.commit_unconfirmed


def test_commit_acknowledgement_loss_is_unknown():
    from contextlib import contextmanager
    from types import SimpleNamespace
    from management_common.postgres.commit_observation import observe, transaction_exit

    raw = SimpleNamespace(info=SimpleNamespace(transaction_status=SimpleNamespace(name="INTRANS")),
                          execute=lambda stmt: SimpleNamespace(fetchone=lambda: [True]))
    @contextmanager
    def lost_ack():
        yield
        raise OSError("commit acknowledgement lost")
    with observe() as evidence:
        with pytest.raises(OSError), transaction_exit(raw, lost_ack()):
            pass
        assert evidence.commit_unconfirmed and not evidence.committed


def test_unknown_request_never_becomes_a_fresh_key_after_retention(kernel, fake, monkeypatch):
    now = "2026-10-01T00:00:00.000Z"
    monkeypatch.setattr("management_portal.hatg.kernel.now_iso", lambda: now)
    call = scheduler_call(idempotency_key="persistent-unknown")
    fake.failures.append(TimeoutError("remote outcome unknown"))
    first = kernel.execute(call, CONTEXT)
    now = "2026-10-08T00:00:00.000Z"
    assert kernel.store.prune(now=now) == 0
    assert kernel.store.get(first.instruction_id)["error"]["commit_state"] == "unknown"
    assert kernel.execute(call, CONTEXT).replayed
    assert len(fake.calls) == 1

    now = "2026-10-08T00:00:00.001Z"
    assert kernel.store.prune(now=now) == 0
    replay = kernel.execute(call, CONTEXT)
    assert replay.replayed
    assert replay.error["commit_state"] == "unknown"
    assert replay.error["details"]["requires_resolution"]
    assert len(fake.calls) == 1


def test_query_failure_preserves_its_physical_side_effect(kernel, tmp_path):
    from dataclasses import replace

    call = scheduler_call()
    declared = kernel._catalog[call.instruction]
    kernel._catalog = {**kernel._catalog, call.instruction: replace(declared, mutates=False)}
    target = tmp_path / "query-output"

    def handler(inv):
        target.write_bytes(b"query side effect")
        raise ValueError("query failed after producing output")

    kernel.binding.handlers[call.instruction] = handler
    result = kernel.execute(call, CONTEXT)
    assert kernel.store.get(result.instruction_id)["error"]["details"]["requires_resolution"]
    assert target.read_bytes() == b"query side effect"
    assert result.error["commit_state"] == "unknown"
    assert result.error["details"]["requires_resolution"]


def test_select_writing_function_observed(kernel):
    from management_common.postgres.commit_observation import observe

    with kernel.store.database.read_current() as conn:
        conn.execute("CREATE TEMP TABLE query_effect(i integer)")
        conn.execute("CREATE FUNCTION pg_temp.record_query() RETURNS void LANGUAGE SQL AS 'INSERT INTO query_effect VALUES(1)'")
        with observe() as evidence:
            conn.execute("SELECT pg_temp.record_query()")
        assert evidence.committed
        assert conn.execute("SELECT count(*) FROM query_effect").fetchone()[0] == 1


def test_repeatable_context_query_retries_read_admission_after_io(kernel):
    from dataclasses import replace
    from management_common.postgres.admission import read_capacity_error

    call = scheduler_call()
    kernel._catalog = {**kernel._catalog, call.instruction: replace(kernel._catalog[call.instruction], mutates=False)}
    kernel.binding.repeatable_capacity_reads = frozenset({call.instruction})
    def read(inv):
        external_effect_possible()
        raise read_capacity_error()
    kernel.binding.handlers[call.instruction] = read
    first = kernel.execute(call, CONTEXT)
    assert first.error["commit_state"] == "not_committed"
    assert first.error["retryable"]
    assert kernel.store.get(first.instruction_id) is None
    kernel.binding.handlers[call.instruction] = lambda inv: {"read": True}
    assert kernel.execute(call, CONTEXT, instruction_id=first.instruction_id).result == {"read": True}
