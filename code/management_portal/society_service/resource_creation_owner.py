"""Parent-authorized cancellation of unpublished Society resource allocations.

Creation owns execution admission and filesystem effects. Society owns the
frozen allocation, its parent and registration check; no original caller replay.
"""
from management_portal.resources import get_resource_service
from management_portal.resources.creation import cancel_resource_creation
from .creation_intents import resident_creation_intent, record_intent_cancellation
from .resident import record_domain as resident_record_domain


def resource_creation(lineage_id, resource_id, actor, *, cancel=False):
    from management_portal import permission_system
    action = 'CancelResourceCreation' if cancel else 'GetResourceCreation'
    if not permission_system.allows(actor, action, {'lineage_id': lineage_id}):
        raise PermissionError('Parent Lineage permission required')
    if not resource_id.startswith('resident_'):
        raise ValueError('This owner supports Resident creation allocations')
    with resident_creation_intent(resource_id, read_only=not cancel) as intent:
        if intent.request.get('payload', {}).get('lineage_id') != lineage_id:
            raise PermissionError('Creation does not belong to the authorized parent Lineage')
        def validate(row, connection):
            from .resident.creation_recovery import validate_unregistered_creation
            validate_unregistered_creation(intent, resource_id, row)
        if cancel:
            return cancel_resource_creation(resource_id, validate=validate,
                record_cancellation=lambda row, conn: record_intent_cancellation(intent, actor, conn))
        observation = get_resource_service().resident_creation_status(resource_id)
        if observation['request'] != intent.request:
            raise ValueError('Creation journal does not match frozen allocation')
        return dict(observation["status"], lineage_id=lineage_id,
            registered=resident_record_domain.find_resident(resource_id) is not None,
            intent_completed=bool(intent.snapshot.get('completed')),
            cancellation=intent.snapshot.get('cancellation'),
            normal_handler_completion=intent.snapshot.get('normal_handler_completion'))
