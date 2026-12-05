"""Process-local evidence for the instruction currently inside its owner."""
import os
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass
class Observation:
    committed: bool = False
    commit_unconfirmed: bool = False
    external_possible: bool = False


_active = ContextVar("owner_commit_observations", default=())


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


@contextmanager
def transaction_exit(raw, boundary):
    """Observe a physical commit, including a lost acknowledgement.

    Read-only transactions do not allocate a PostgreSQL transaction ID.
    A body exception rolls back; only failures after the body returned can
    obscure a commit. Never let observation turn a rollback into a commit.
    """
    observers = _active.get()
    if not observers:
        with boundary:
            yield
        return
    assigned = False
    try:
        with boundary:
            yield
            if raw.info.transaction_status.name == "INTRANS":
                assigned = raw.execute("SELECT pg_current_xact_id_if_assigned() IS NOT NULL").fetchone()[0]
    except BaseException as exc:
        sqlstate = getattr(exc, "sqlstate", None) or ""
        rolled_back = sqlstate.startswith("23") or (sqlstate.startswith("40") and sqlstate != "40003")
        if assigned and not rolled_back:
            for observer in observers:
                observer.commit_unconfirmed = True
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


@contextmanager
def observe_autocommit(raw, statement, *, batch=False):
    """A SELECT can call a writing function. Inspect its xid before the usual single-statement commit.

    Keep autocommit-only commands and batches on their original execution path.
    Their boundary cannot exclude a side effect if a later statement fails.
    """
    observers = _active.get()
    if not observers or not raw.autocommit or raw.info.transaction_status.name != "IDLE":
        yield
        return
    text = statement if isinstance(statement, str) else statement.as_string(raw)
    tokens = text.lstrip().split(None, 1)
    if not batch and tokens and tokens[0].upper() in {"SELECT", "WITH", "INSERT", "UPDATE", "DELETE", "MERGE"} and ";" not in text:
        with transaction_exit(raw, raw.transaction()):
            yield
        return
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
