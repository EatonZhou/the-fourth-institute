"""Recover cancellation of an accepted TAU input after the runner exits."""
from management_common.tasks import runtime as task_runtime
from management_common.tasks import store
from management_common.terminal_status import TERMINAL_STATUSES
from .tau_residents import TAU_ACTOR

KIND = 'tau-input-cancellation'


def enqueue(run_id, case_id, resident_id, message_id):
    with store.database().transaction() as connection:
        store.enqueue(connection, kind=KIND, task_id=message_id, subject=resident_id, actor=TAU_ACTOR,
                      payload={'resident_id': resident_id, 'run_id': run_id, 'case_id': case_id})


def confirmed(resident_id, message_id):
    with store.database().read() as connection:
        row = store.read_task(connection, KIND, message_id)
    return bool(row and row['subject'] == resident_id and row['state'] == 'succeeded')


def run(message_id, payload):
    from management_portal.hatg import isa_client
    from management_portal.society_service.resident.handoff import cancel_resident_invocation

    resident_id = payload['resident_id']
    state = isa_client.call(TAU_ACTOR, 'GetInputState', {
        'resident_id': resident_id, 'message_id': message_id,
    })['input_state']
    if state.get('message_id') != message_id:
        raise ValueError('TAU cancellation observation returned a different input')
    if state.get('state') in TERMINAL_STATUSES:
        return None
    if state.get('state') != 'cancelling':
        cancel_resident_invocation(resident_id, TAU_ACTOR, message_id)
    return 5


def expired(message_id, payload, reason):
    # The scanner records the fenced terminal failure in the task.
    return None


def register_handlers():
    from management_portal.distribution.tasks import register_handlers as register_distribution
    register_distribution()
    task_runtime.register(KIND, run, expired)
