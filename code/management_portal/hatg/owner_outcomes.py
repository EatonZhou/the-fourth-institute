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


_delivery = ContextVar("hatg_delivery_target", default=None)


@contextmanager
def delivery_target(resident_id, message_id):
    token = _delivery.set((resident_id, message_id))
    try:
        yield
    finally:
        _delivery.reset(token)


def accepted_input(connection, resident_id, message_id):
    if _delivery.get() == (resident_id, message_id):
        confirmed("DeliverMessage", {"resident_id": resident_id},
                  {"resident_id": resident_id, "message_id": message_id}, connection=connection)
