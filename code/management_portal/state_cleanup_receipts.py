"""Use each receiving service's existing instruction receipts for lost RPC replies."""

from contextlib import contextmanager, ExitStack
from hashlib import sha256
import json

from management_common.clock import utc_now_iso
from management_common.state.deletions import SERVICES
from .hatg.contracts import InstructionCall
from .hatg.declarations import InstructionDeclaration
from .hatg.kernel import local_kernel, new_instruction_id


class _Receipt:
    def __init__(self, owner, store, connection, caller, cause, kind, step):
        self.store = store
        self.connection = connection
        self.caller = caller
        self.cause = cause
        args = dict(cause=cause, kind=kind, step=step)
        digest = sha256(json.dumps(args, sort_keys=True).encode()).hexdigest()
        self.declaration = InstructionDeclaration(
            "ApplyDeletionCleanup",
            "state",
            owner,
            "Apply a frozen deletion step",
            mutates=True,
        )
        self.call = InstructionCall(
            "ApplyDeletionCleanup", args, idempotency_key=digest
        )
        self.id = new_instruction_id(owner)

    def replay(self):
        row, replayed = self.store.begin(
            instruction_id=self.id,
            call=self.call,
            caller=self.caller,
            declaration=self.declaration,
            entry="service",
            scope=("deletion", self.cause),
            now=utc_now_iso(),
        )
        if replayed and row["status"] != "committed":
            raise RuntimeError("Deletion step has an unsettled service receipt")
        return replayed

    def commit(self):
        self.store.finish(self.id, status="committed", now=utc_now_iso())


@contextmanager
def owner_receipt(service, caller, cause, kind, step):
    owner = "lineage" if service == "SocietyService" else SERVICES[service]
    kernel = local_kernel(owner)
    if kernel is None or kernel.store is None:
        raise RuntimeError(
            "Deletion cleanup receiver has not installed its receipt store"
        )
    store = kernel.store
    # The receiving service owns this transaction. A failure discards the
    # provisional receipt. External effects use the domain's idempotent delete.
    with ExitStack() as stack:
        if service == "ExecutionService":
            from management_common.postgres.database import atomic_transaction
            from management_common.portal.database import portal_database

            stack.enter_context(
                atomic_transaction(
                    store.database, portal_database(schema="execution_runtime")
                )
            )
        conn = stack.enter_context(store.database.transaction())
        yield _Receipt(owner, store, conn, caller, cause, kind, step)
