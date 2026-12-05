"""Bind a domain completion witness to the exact recorded invocation."""
from contextlib import contextmanager
from contextvars import ContextVar


_current = ContextVar("hatg_owner_outcome", default=None)


@contextmanager
def collecting(invocation, store):
    token = _current.set((invocation, store))
    try:
        yield
    finally:
        _current.reset(token)


def confirmed(name, targets, result, *, connection=None):
    current = _current.get()
    if current is None:
        return
    inv, store = current
    if store is None or inv.name != name or any(inv.argument(k) != v for k, v in targets.items()):
        return
    store.save_owner_result(inv.instruction_id, result, connection=connection, declaration=inv.declaration)
