"""Process-local evidence for the instruction currently inside its owner."""
import os
import sys
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass
class Observation:
    committed: bool = False
    commit_unconfirmed: bool = False
    external_possible: bool = False


_active = ContextVar("owner_commit_observations", default=())
_XID = "SELECT pg_catalog.pg_current_xact_id_if_assigned() IS NOT NULL"


# Guard Python operations outside PostgreSQL that can outlive an exception.
# A hook examines only the event type and open flags. No arguments are retained.
_EXTERNAL_EVENTS = frozenset({
    "os.remove", "os.rename", "os.mkdir", "os.rmdir", "os.symlink", "os.link",
    "os.truncate", "os.chmod", "os.chown", "os.utime", "os.system", "os.kill",
    "os.setxattr", "os.removexattr", "os.fork", "os.exec", "os.posix_spawn",
    "subprocess.Popen", "socket.sendto", "socket.sendmsg", "shutil.copyfile",
})
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


def _observe_external_event(event, args):
    if not _active.get():
        return
    if (event in _EXTERNAL_EVENTS
            or (event == "open" and len(args) == 3 and isinstance(args[2], int) and args[2] & _WRITE_FLAGS)
            or (event == "socket.connect" and len(args) == 2 and isinstance(args[1], tuple))):
        external_effect_possible()


sys.addaudithook(_observe_external_event)


@contextmanager
def observe():
    observation = Observation()
    token = _active.set((*_active.get(), observation))
    try:
        yield observation
    finally:
        _active.reset(token)


def needs_commit_evidence():
    # A confirmed commit is permanent for that observer. A nested instruction
    # still starts empty, and an external effect alone cannot prove a DB commit.
    observers = _active.get()
    # A commit seen by the innermost observer was seen by all of its parents.
    return bool(observers) and not observers[-1].committed


def _commit_failed(observers, exc):
    sqlstate = getattr(exc, "sqlstate", None) or ""
    if sqlstate.startswith("23") or (sqlstate.startswith("40") and sqlstate != "40003"):
        return
    for observer in observers:
        observer.commit_unconfirmed = True


@contextmanager
def transaction_exit(raw, boundary):
    """Observe a physical commit, including a lost acknowledgement.

    Only a physical write-capable boundary needs an xid check. A body
    exception rolls back. Only failures after the body returned can obscure
    a commit. Report each outcome to every active observer.
    """
    observers = _active.get()
    assigned = False
    try:
        with boundary as transaction:
            yield transaction
            if needs_commit_evidence() and raw.info.transaction_status.name == "INTRANS":
                # Independent borrowers may use dict or custom row factories.
                from psycopg.rows import tuple_row
                cursor = raw.execute(_XID)
                cursor.row_factory = tuple_row
                assigned = cursor.fetchone()[0]
    except BaseException as exc:
        if assigned:
            _commit_failed(observers, exc)
        raise
    if assigned:
        for observer in observers:
            observer.committed = True


def observed_failure_state(exc, state, evidence, *, io_instrumented=False):
    """A local failure can disprove a commit only when every possible effect is accounted for."""
    from management_common.operation.errors import OperationError
    if state == "committed":
        return state
    if evidence.committed or evidence.commit_unconfirmed or evidence.external_possible:
        return "unknown"
    if state == "unknown" and not isinstance(exc, OperationError):
        if io_instrumented or not isinstance(exc, OSError):
            return "not_committed"
    return state


def external_effect_possible():
    for observer in _active.get():
        observer.external_possible = True


def execute_statement(raw, statement, parameters, prepare):
    """Observe a single write-capable autocommit, including function calls."""
    if (not raw.autocommit or not needs_commit_evidence() or raw.domain_read_only
            or raw.info.transaction_status.name != "IDLE"):
        return raw.execute(statement, parameters, prepare=prepare)
    import psycopg
    if not raw.can_pipeline_statement:
        with raw.transaction():
            return raw.execute(statement, parameters, prepare=prepare)

    # All four commands are independent of prior results. Keep explicit
    # BEGIN/COMMIT: errors on deferred constraints must be delivered as a
    # COMMIT result, not as an error during the pipeline's final Sync.
    observers = _active.get()
    committing = False
    try:
        with raw.pipeline():
            raw.execute("BEGIN")
            result = raw.execute(statement, parameters, prepare=prepare)
            probe = raw.execute(_XID)
            committing = True
            raw.execute("COMMIT")
        if probe.fetchone()[0]:
            for observer in observers:
                observer.committed = True
    except BaseException as exc:
        # A statement error aborts the transaction and skips all commands
        # through Sync. A lost response after dispatch may hide a commit.
        status = raw.pgconn.transaction_status
        if committing and status != psycopg.pq.TransactionStatus.INERROR:
            _commit_failed(observers, exc)
        if status in (psycopg.pq.TransactionStatus.INERROR, psycopg.pq.TransactionStatus.INTRANS):
            try:
                raw.rollback()
            except Exception:
                raw.close()
        elif status != psycopg.pq.TransactionStatus.IDLE:
            raw.close()
        raise
    result.check_status(statement)
    return result


def observe_batch(raw):
    """Scripts and batches may commit before a later failure."""
    if not raw.autocommit or not needs_commit_evidence() or raw.info.transaction_status.name != "IDLE":
        return nullcontext()
    return _observe_batch(_active.get())


@contextmanager
def _observe_batch(observers):
    try:
        yield
    except BaseException:
        # A batch can have partially committed. The caller may also have lost the completion response.
        for observer in observers:
            observer.commit_unconfirmed = True
        raise
    else:
        for observer in observers:
            observer.committed = True
