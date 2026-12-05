"""Resolve personal conversation references against the current Resident ACL."""
from ...hatg import isa_client
from ...identity.presentation_store import get_portal_ui_state_store
from ...workbench.personal_bindings import personal_scope

NAMESPACE = 'paper.conversations'


def _workspace_key(actor, scope):
    match = personal_scope(scope)
    if not match or match[1] != actor:
        raise PermissionError('Paper conversation belongs to a different user')
    return match[2]


def lookup(*, actor, scope):
    _workspace_key(actor, scope)
    entry = get_portal_ui_state_store().get(actor, NAMESPACE, scope)
    if not entry:
        return {}
    resident = isa_client.call(actor, 'GetResident', {'resident_id': entry['value']['resident_id']})['resident']
    return {key: resident[key] for key in ('resident_id', 'lineage_id')}


def catalog(actor):
    from ...resources.directory.registrations import is_deleted

    items, deleted = [], []
    for entry in get_portal_ui_state_store().list(actor, NAMESPACE):
        key = _workspace_key(actor, entry['key'])
        resident_id = entry['value']['resident_id']
        reference = {'workspace_key': key, 'resident_id': resident_id}
        try:
            resident = isa_client.call(actor, 'GetResident', {'resident_id': resident_id})['resident']
        except isa_client.InstructionError as error:
            if error.code == 'instruction.forbidden':
                continue
            if error.code != 'instruction.not_found':
                raise
            if is_deleted(resident_id, kind='resident'):
                deleted.append(reference)
            continue
        items.append({**reference, 'state': 'bound', 'title': resident.get('title') or key})
    return items, deleted
