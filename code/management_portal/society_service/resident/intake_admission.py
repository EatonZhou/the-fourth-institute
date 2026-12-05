"""Trusted in-process admission boundary for graph-originated messages.

Preparation and receipt projection do not hold the graph's execution lock.
The intake owner enters the supplied guard before each durable transition,
in the same lock order as definition changes: graph, then Resident.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable, ContextManager, Iterator

from management_common.operation.errors import OperationError

_GUARDS: ContextVar[tuple] = ContextVar('resident_intake_guards', default=())


@dataclass
class Admission:
    resident_id: str
    message_id: str
    guard: Callable[[], ContextManager]
    accept: Callable[[str], None]
    on_insert: Callable | None = None
    accepted: bool = False

    def committed(self):
        if not self.accepted:
            try:
                self.accept(self.message_id)
            except Exception as exc:
                # The input is already durable. A bookkeeping failure must
                # never release its delivery reservation as an uncommitted send.
                raise OperationError(
                    'Resident input accepted; Lineage receipt update failed',
                    code='lineage.receipt_pending', commit_state='committed',
                    details={'domain_committed': True, 'message_id': self.message_id},
                ) from exc
            self.accepted = True


@contextmanager
def bind(resident_id: str, message_id: str, guard: Callable[[], ContextManager],
         accept: Callable[[str], None], *, on_insert=None) -> Iterator[Admission]:
    admission = Admission(resident_id, message_id, guard, accept, on_insert)
    token = _GUARDS.set((*_GUARDS.get(), admission))
    try:
        yield admission
    finally:
        _GUARDS.reset(token)


@contextmanager
def scope(resident_id: str, message_id: str) -> Iterator[None]:
    from contextlib import ExitStack
    with ExitStack() as stack:
        for admission in _GUARDS.get():
            if admission.resident_id == resident_id and admission.message_id == message_id:
                stack.enter_context(admission.guard())
        yield


def committed(resident_id: str, message_id: str) -> None:
    """The intake owner calls this after acceptance, before releasing admission."""
    for admission in _GUARDS.get():
        if admission.resident_id == resident_id and admission.message_id == message_id:
            admission.committed()


def before_insert(connection, resident_id, message_id):
    """Run route accounting once, before the first durable target admission."""
    for binding in _GUARDS.get():
        if binding.resident_id != resident_id or binding.message_id != message_id or not binding.on_insert:
            continue
        existing = connection.execute("""
            SELECT 1 FROM conversation_input_states WHERE resident_id=%s AND message_id=%s
            UNION ALL SELECT 1 FROM resident_mailbox WHERE resident_id=%s AND message_id=%s LIMIT 1
        """, (resident_id, message_id, resident_id, message_id)).fetchone()
        if not existing:
            binding.on_insert(connection)
