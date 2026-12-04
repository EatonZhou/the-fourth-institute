"""Process-local evidence for the instruction currently inside its owner."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass
class Observation:
    committed: bool = False
    commit_unconfirmed: bool = False
    external_possible: bool = False


_active = ContextVar("owner_commit_observations", default=())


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


def external_effect_possible():
    for observer in _active.get():
        observer.external_possible = True
