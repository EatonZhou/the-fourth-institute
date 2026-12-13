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


def resident_titles(actor, resident_ids):
    """Resolve normal catalog rows together. Missing rows need GetResident's exact error."""
    from management_portal.permission_system import readable_ids

    ids = list(dict.fromkeys(identifier for identifier in resident_ids if identifier))
    if len(ids) < 2:
        return {}
    allowed = readable_ids("GetResident", "resident_id", ids, actor=actor)
    wanted = [identifier for identifier in ids if identifier in allowed]
    found = {}
    for start in range(0, len(wanted), 50):
        batch = wanted[start:start + 50]
        result = isa_client.call(actor, 'SearchResidents', {'resident_ids': batch, 'limit': len(batch)})
        found.update((row['resident_id'], row) for row in result['residents'] if row['resident_id'] in allowed)
    return found


def catalog(actor):
    from ...resources.directory.registrations import is_deleted

    items, deleted = [], []
    entries = [(_workspace_key(actor, entry['key']), entry['value']['resident_id'])
               for entry in get_portal_ui_state_store().list(actor, NAMESPACE)]
    titles = resident_titles(actor, (resident_id for _, resident_id in entries))
    for key, resident_id in entries:
        reference = {'workspace_key': key, 'resident_id': resident_id}
        try:
            resident = titles.get(resident_id) or isa_client.call(
                actor, 'GetResident', {'resident_id': resident_id},
            )['resident']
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
