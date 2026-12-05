"""Resumable Resident effects. The business task owns both the cursor and its lease."""

from __future__ import annotations

import secrets
from contextlib import contextmanager

from management_common.database.time import epoch_seconds
from management_common.json_columns import json_text
from management_common.tasks import store as tasks
from .. import invariant_locks


class LifecycleAttemptFailed(RuntimeError):
    """An external attempt is confirmed terminal. A new attempt may be issued."""


class LifecycleStepPending(Exception):
    """An external attempt is still running."""


class LifecyclePermanentFailure(RuntimeError):
    """The owner must review the frozen evidence."""


KINDS = {
    "registration_abort": "society.registration_compensation",
    "discard_unattached_branch": "society.discard_branch",
    "workspace_document": "society.workspace_document",
    "directory_dependencies": "society.workspace_transfer",
}
CONTEXT = "society.resident_context_cleanup"
TASK_KINDS = (*KINDS.values(), CONTEXT)
ACTIVE = "('queued','running','expiring')"


def task_kind(steps):
    return KINDS.get(steps[0]["kind"], CONTEXT) if steps else CONTEXT


def table():
    return tasks.schema() + ".tasks"


def _by_id(c, operation_id, *, lock=False):
    return c.execute(
        f"SELECT * FROM {table()} WHERE task_id=%s AND kind=ANY(%s)"
        + (" FOR UPDATE" if lock else ""),
        (operation_id, list(TASK_KINDS)),
    ).fetchone()


def _pending(c, rid):
    # A failed operation with unconsumed effects still gates subsequent work.
    return c.execute(
        f"SELECT * FROM {table()} WHERE subject=%s AND kind=ANY(%s) "
        "AND state NOT IN ('succeeded','cancelled') FOR UPDATE",
        (rid, list(TASK_KINDS)),
    ).fetchone()


def _progress(c, row, progress):
    c.execute(
        f"UPDATE {table()} SET progress=%s,updated_at=clock_timestamp() WHERE kind=%s AND task_id=%s",
        (json_text(progress), row["kind"], row["task_id"]),
    )


def _admission_lock(c, resident_id):
    c.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
        ("society.lifecycle:" + resident_id,),
    )


class ResidentLifecycleOperations:
    def __init__(self, store):
        self.store = store

    def _insert(self, c, operation_id, resident_id, steps, transfer=None):
        _admission_lock(c, resident_id)
        if _pending(c, resident_id):
            raise ValueError("Resident has a pending lifecycle operation")
        payload = {"resident_id": resident_id, "stream": "lifecycle:" + resident_id}
        if transfer is not None:
            payload["transfer"] = transfer
        kind = task_kind(steps)
        if not tasks.enqueue(
            c, kind=kind, task_id=operation_id, payload=payload, subject=resident_id
        ):
            raise ValueError("Resident lifecycle operation identity already used")
        _progress(
            c, {"kind": kind, "task_id": operation_id}, {"steps": steps, "next_step": 0}
        )
        return operation_id

    def enqueue(self, resident_id, steps):
        operation_id = "resident-operation_" + secrets.token_hex(12)
        return self.store.database.write(
            lambda c: self._insert(c, operation_id, resident_id, steps)
        )

    def enqueue_cleanup(self, resident_id, steps):
        def append(c):
            _admission_lock(c, resident_id)
            row = _pending(c, resident_id)
            if row is None:
                return self._insert(
                    c, "resident-operation_" + secrets.token_hex(12), resident_id, steps
                )
            if row["state"] == "failed":
                raise ValueError("Resident lifecycle operation requires review: " + row["task_id"])
            p = row["progress"]
            for step in steps:
                if step not in p["steps"][p["next_step"] :]:
                    p["steps"].append(step)
            _progress(c, row, p)
            return row["task_id"]

        return self.store.database.write(append)

    @contextmanager
    def prepare(self, resident_id, rollback_steps, *, operation_id=""):
        if invariant_locks.lock_held():
            raise RuntimeError("Preparation must run outside state scopes")
        operation_id = operation_id or "resident-operation_" + secrets.token_hex(12)
        with invariant_locks.resident_lifecycle_lock(operation_id) as owned:
            if not owned:
                raise RuntimeError("Preparation operation is already owned")

            def reserve(c):
                row = _by_id(c, operation_id, lock=True)
                if row is None:
                    return self._insert(
                        c, operation_id, resident_id, rollback_steps(operation_id)
                    )
                if row["subject"] != resident_id or row["state"] not in (
                    "queued",
                    "running",
                ):
                    raise ValueError("Preparation identity is unavailable")

            self.store.database.write(reserve)
            yield operation_id

    def _preparation(self, operation_id, change):
        def edit(c):
            row = _by_id(c, operation_id, lock=True)
            if (
                not row
                or row["state"] not in ("queued", "running")
                or row["kind"] != KINDS["registration_abort"]
            ):
                raise ValueError("Registration preparation unavailable")
            p = row["progress"]
            if p["next_step"] or p["steps"][0]["kind"] != "registration_abort":
                raise ValueError("Registration preparation already consumed")
            change(p)
            _progress(c, row, p)
            if p["next_step"] >= len(p["steps"]):
                c.execute(
                    f"UPDATE {table()} SET state='succeeded',ended_at=clock_timestamp(),"
                    "lease_owner=NULL,lease_until=NULL WHERE kind=%s AND task_id=%s",
                    (row["kind"], operation_id),
                )

        self.store.database.write(edit)

    def record_creation_attempt(self, operation_id, *, request_id, instruction_id):
        self._preparation(
            operation_id,
            lambda p: p["steps"][0].update(
                creation_operation_id=operation_id,
                creation_request_id=request_id,
                creation_instruction_id=instruction_id,
            ),
        )

    def stage_preparation_execution(self, operation_id, request):
        def stage(p):
            step = p["steps"][0]
            if step.get("execution_request") not in (None, request):
                raise ValueError("Registration execution request cannot change")
            step["execution_request"] = request
            ack = {
                "kind": "execution_ack",
                "execution_id": request["execution_id"],
                "actor": request["actor"],
            }
            if ack not in p["steps"]:
                p["steps"].append(ack)

        self._preparation(operation_id, stage)

    def commit_preparation(self, operation_id):
        # Bypass compensation after publication, retaining the original indices.
        self._preparation(operation_id, lambda p: p.update(next_step=1))

    def pending(self, resident_id, *, operation_id=None):
        args = [resident_id, list(TASK_KINDS)]
        where = "subject=%s AND kind=ANY(%s) AND state NOT IN ('succeeded','cancelled')"
        if operation_id is not None:
            where += " AND task_id=%s"
            args.append(operation_id)
        with self.store.database.read() as c:
            return (
                c.execute(
                    f"SELECT 1 FROM {table()} WHERE {where} LIMIT 1", args
                ).fetchone()
                is not None
            )

    def cancel_transfers_for_deletion(self, resident_ids):
        def cancel(c):
            for rid in sorted(resident_ids):
                _admission_lock(c, rid)
                row = _pending(c, rid)
                if not row:
                    continue
                p = row["progress"]
                skipped = {
                    i
                    for i, s in enumerate(p["steps"])
                    if i >= p["next_step"]
                    and s["kind"]
                    in (
                        "directory_dependencies",
                        "workspace_finish",
                        "resident_detach",
                        "workspace_document",
                    )
                }
                p["skipped"] = sorted(set(p.get("skipped", ())) | skipped)
                _progress(c, row, p)

        self.store.database.write(cancel)

    def enqueue_transfer(self, resident_id, steps, source_id, target_id):
        from management_portal.hatg.kernel import current_instruction_id

        operation_id = "resident-operation_" + secrets.token_hex(12)
        transfer = {
            "source_lineage_id": source_id,
            "target_lineage_id": target_id,
            "instruction_id": current_instruction_id(),
        }
        return self.store.database.write(
            lambda c: self._insert(c, operation_id, resident_id, steps, transfer)
        )

    def transfer(self, operation_id):
        with self.store.database.read() as c:
            row = _by_id(c, operation_id)
        if not row or "transfer" not in row["payload"]:
            raise KeyError("Resident workspace transfer not found")
        return {
            "operation_id": operation_id,
            "resident_id": row["subject"],
            **row["payload"]["transfer"],
        }

    def observe_committed_transfer(self, operation_id, resident_id):
        with self.store.database.read() as c:
            row = _by_id(c, operation_id)
        if not row or "transfer" not in row["payload"]:
            raise KeyError("Resident workspace transfer not found")
        if row["subject"] != resident_id:
            raise ValueError("Resident workspace transfer identity mismatch")
        state, error, p = row["state"], row["last_error"], row["progress"]
        terminal = state in ("succeeded", "cancelled", "failed")
        status = (
            ("completed" if state == "succeeded" else state)
            if terminal
            else ("retrying" if error else "pending")
        )
        result = dict(
            operation_id=operation_id,
            resident_id=resident_id,
            operation_type="workspace_transfer",
            terminal=terminal,
            status=status,
            phase=status,
            error=None,
            retry_at=None,
        )
        if error:
            result["error"] = {"message": error, "retryable": not terminal}
        if not terminal:
            i, steps = p["next_step"], p["steps"]
            result.update(
                phase=steps[i]["kind"] if i < len(steps) else "finalizing",
                completed_steps=i,
                total_steps=len(steps),
                retry_at=epoch_seconds(row["next_attempt_at"]) or None,
            )
        return result

    def ready(self):
        # Explicit diagnostic for callers inspecting which effects can be resumed.
        with self.store.database.read() as c:
            rows = c.execute(
                f"SELECT task_id FROM {table()} WHERE kind=ANY(%s) AND state='queued' "
                "AND next_attempt_at<=clock_timestamp() ORDER BY next_attempt_at,task_id",
                (list(TASK_KINDS),),
            ).fetchall()
        available = []
        for row in rows:
            with invariant_locks.resident_lifecycle_lock(row["task_id"]) as owned:
                if owned:
                    available.append(row["task_id"])
            if len(available) == 32:
                break
        return available

    def run(self, operation_id, apply):
        if invariant_locks.lock_held():
            raise RuntimeError("Lifecycle effects must run outside state scopes")
        with invariant_locks.resident_lifecycle_lock(operation_id) as owned:
            if not owned:
                return ""
            job = tasks.current_attempt()
            if (
                not job
                or job["task_id"] != operation_id
                or job["kind"] not in TASK_KINDS
            ):

                def claim(c):
                    row = _by_id(c, operation_id)
                    if row is not None:
                        return tasks.claim_one(
                            c,
                            "society-sync:" + secrets.token_hex(12),
                            row["kind"],
                            operation_id,
                            owner_service="SocietyService",
                            lease_seconds=300,
                        )

                job = self.store.database.write(claim)
            if not job:
                return ""
            while True:

                def read(c):
                    row = _by_id(c, operation_id, lock=True)
                    if not tasks.owned_attempt(c, job):
                        return None
                    p = row["progress"]
                    if p["next_step"] >= len(p["steps"]):
                        return row["subject"] if tasks.finish(c, job) else None
                    return p

                p = self.store.database.write(read)
                if not isinstance(p, dict):
                    return p or ""
                index = p["next_step"]
                step = p["steps"][index]
                attempt = p.get("step_attempt", 0)
                effect_id = f"{operation_id}:{index}" + (
                    f":retry-{attempt}" if attempt else ""
                )
                error = None
                try:
                    if index not in p.get("skipped", ()):
                        apply(effect_id, step)
                except Exception as exc:
                    error = exc

                def save(c):
                    row = _by_id(c, operation_id, lock=True)
                    if not tasks.owned_attempt(c, job):
                        return False
                    latest = row["progress"]
                    if latest["next_step"] != index:
                        return True
                    if error is None:
                        latest.pop("step_attempt", None)
                        latest["next_step"] += 1
                        _progress(c, row, latest)
                        return True
                    if isinstance(error, LifecycleAttemptFailed):
                        latest["step_attempt"] = attempt + 1
                    reason = (
                        ""
                        if isinstance(error, LifecycleStepPending)
                        else f"{type(error).__name__}: {error}"[:2000]
                    )
                    if isinstance(error, LifecyclePermanentFailure):
                        tasks.finish(
                            c, job, state="failed", error=reason, progress=latest
                        )
                    else:
                        tasks.finish(c, job, delay=5, error=reason, progress=latest)
                    return False

                if not self.store.database.write(save):
                    return ""

    def health(self):
        with self.store.database.read() as c:
            row = c.execute(
                f"SELECT count(*) FILTER (WHERE state IN {ACTIVE}) AS pending,"
                f"count(*) FILTER (WHERE state='failed') AS failed,"
                f"coalesce(max(nullif(last_error,'Waiting for retry')) FILTER (WHERE state IN {ACTIVE}),'') AS last_error "
                f"FROM {table()} WHERE kind=ANY(%s)",
                (list(TASK_KINDS),),
            ).fetchone()
        return dict(row)


def register_handlers():
    from management_portal.resources.business_tasks import register
    from .lifecycle_steps_domain import resume_resident_lifecycle_operation

    def run(operation_id, payload):
        # The shared scanner may acquire its lease while prepare() still holds
        # the advisory lock. Defer and let that identity transaction finish.
        return None if resume_resident_lifecycle_operation(operation_id) else 1

    def expired(operation_id, payload, reason):
        from .record_domain import lifecycle_operations

        operations = lifecycle_operations()
        job = tasks.current_attempt()
        with invariant_locks.resident_lifecycle_lock(operation_id) as owned:
            if not owned:
                raise RuntimeError("Resident lifecycle effect still executing")
            operations.store.database.write(
                lambda c: tasks.finish(c, job, state="failed", error=reason)
            )

    for kind in TASK_KINDS:
        register(kind, run, expired)
