"""Temporary Workspace permissions: exact resource, instructions and recipient.

The caller supplies authenticated ISA transports. No actor is accepted as an
override and no transport is promoted to a human or administrator identity.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from management_portal.runtime.shared_state import atomic_replace_json
from .compatibility import test_actor


def _journal(root: Path, *, preparing=False):
    root = Path(root).resolve()
    path = root / 'fixture-workspace-grants.json'
    legacy = root / 'fixture-access.json'
    source = path if path.exists() or path.is_symlink() else legacy
    if source.is_symlink():
        raise ValueError('Fixture access journal cannot be a symlink')
    state = json.loads(source.read_text()) if source.exists() else {
        'evidence_dir': str(root), 'grants': [],
    }
    if state.get('evidence_dir') != str(root):
        raise ValueError('Fixture access journal belongs to another case')
    # A caller may save the public readiness result under the old name.
    # Persist original keys and receipts before returning any such result,
    # including a check that needed no loan. Retain old evidence in place.
    if preparing and source != path:
        atomic_replace_json(path, state)
    return path, state


def prepare_workspace_access(root: Path, workspace_id: str, *, check, issue=None):
    """Check as the test user; optionally borrow only its two missing actions.

    ``check`` is the recipient's authenticated ISA; ``issue`` belongs to an
    authorized controller who actually holds these actions. A missing issuer
    returns an explicit prerequisite, never a fake ready result. Each saved key
    is reused after an ambiguous reply. The framework revokes as recipient.
    """
    if not re.fullmatch(r'workspace_[0-9a-f]{12}', workspace_id):
        raise ValueError('Expected an exact Workspace ID')
    path, state = _journal(root, preparing=True)
    principal = test_actor()
    checks = []
    for action in ('UpdateWorkspaceFile', 'UnregisterResource'):
        arguments = {'principal_id': principal, 'a': action, 'resource_id': workspace_id}
        # A named A node is not the instruction contract: the active scheme
        # can map an instruction's arguments to other nodes/resources. Check
        # the actual call, without writing a file or unregistering anything.
        call_arguments = ({'address': workspace_id + '/file/tau-access-probe.txt', 'content': ''}
                          if action == 'UpdateWorkspaceFile' else {'resource_id': workspace_id})
        permission = {'principal_id': principal, 'instruction': action, 'arguments': call_arguments}
        grant = next((g for g in state['grants'] if g['arguments'] == arguments
                      and not g.get('rejected') and not g.get('released')), None)
        result = check('CheckInstructionPermission', permission)
        if result.get('principal_id') != principal or not isinstance(result.get('allowed'), bool):
            raise ValueError('Workspace permission check returned another principal or no decision')
        if issue is not None and (not result['allowed'] or (grant is not None and not grant.get('receipt'))):
            if grant is None:
                from uuid import uuid4
                grant = {'arguments': arguments, 'key': 'tau-workspace-access:' + uuid4().hex}
                state['grants'].append(grant)
                atomic_replace_json(path, state)
            if not grant.get('receipt'):
                from management_portal.hatg.contracts import InstructionError
                try:
                    receipt = issue('CreateTemporaryCredential', {**arguments, 'expires_in_seconds': 3600}, key=grant['key'])
                except InstructionError as error:
                    if error.code in {'instruction.forbidden', 'instruction.invalid_arguments', 'instruction.not_found'}:
                        grant['rejected'] = error.code
                        atomic_replace_json(path, state)
                    raise
                if any(receipt.get(k) != v for k, v in arguments.items()) or not receipt.get('credential_id'):
                    raise ValueError('Temporary permission receipt does not match this fixture')
                grant['receipt'] = receipt
                atomic_replace_json(path, state)
            result = check('CheckInstructionPermission', permission)
            if result.get('principal_id') != principal or not isinstance(result.get('allowed'), bool):
                raise ValueError('Workspace permission check returned another principal or no decision')
        checks.append({'instruction': action, 'allowed': result.get('allowed') is True,
                       'requests': result.get('requests', []),
                       'receipt_pending': bool(grant and not grant.get('receipt') and not grant.get('rejected'))})
    ready = all(row['allowed'] and not row['receipt_pending'] for row in checks)
    return {'workspace_id': workspace_id, 'principal_id': principal,
            'ready': ready, 'checks': checks,
            'reason': '' if ready else ('workspace_permission_receipt_pending'
                if any(row['receipt_pending'] for row in checks) else 'workspace_permission_required')}


def release_workspace_access(root: Path, *, instruction):
    """Return only this case's receipts; permission failures remain pending."""
    path, state = _journal(root)
    principal = test_actor()
    identity_fields = ('principal_id', 'issued_by', 'a', 'resource_id')
    released = []
    active = None
    for grant in state['grants']:
        if grant.get('released') or grant.get('rejected'):
            continue
        receipt = grant.get('receipt')
        if not receipt:
            raise RuntimeError('Workspace permission request has no receipt; resume its original issuer/key before cleanup')
        if receipt.get('principal_id') != principal:
            raise ValueError('Fixture credential belongs to another recipient')
        cid = receipt.get('credential_id')
        if not all(isinstance(receipt.get(field), str) and receipt[field]
                   for field in ('credential_id', *identity_fields)):
            raise ValueError('Fixture credential receipt is incomplete')
        if active is None:
            permissions = instruction('GetEffectivePermissions', {'principal_id': principal})
            temporary = permissions.get('temporary')
            if (permissions.get('principal_id') != principal or not isinstance(temporary, list)
                    or any(not isinstance(item, dict) or not isinstance(item.get('credential_id'), str)
                           or not item['credential_id'] for item in temporary)):
                raise ValueError('Temporary credential listing is incomplete')
            active = {item['credential_id']: item for item in temporary}
            if len(active) != len(temporary):
                raise ValueError('Temporary credential listing contains duplicate IDs')
        # A completed Workspace deletion or expiry may already remove this
        # recorded credential. Only its recipient's formal listing proves that.
        if cid in active:
            if any(active[cid].get(field) != receipt[field] for field in identity_fields):
                raise ValueError('Listed temporary credential does not match this fixture')
            result = instruction('RevokeTemporaryCredential', {'credential_id': cid}, key=grant['key'] + ':revoke')
            if result.get('revoked') != cid:
                raise RuntimeError('Temporary permission revocation was not confirmed')
        grant['released'] = True
        atomic_replace_json(path, state)
        released.append(cid)
    return released


def repair_pending_cleanup_access(scope_id, resource_id, *, check, issue, request_id):
    """Operator entry point for a *live, explicitly created* test allocation.

    Both ISA transports are authenticated by their callers. Recover a loan
    with its original key on ambiguous delivery. No grant is kept in a job.
    """
    from management_common.resource.lifecycle import LifecycleStore
    from management_portal.resources.creation import get_resource_creation
    from .tau_fixtures import _resource_type

    principal = test_actor()
    lifecycle = LifecycleStore()
    scope = lifecycle.scope(scope_id)
    if not scope or scope['actor'] != principal or scope['state'] != 'closing':
        raise ValueError('Cleanup requires the original closing test scope')
    if resource_id not in lifecycle.pending(scope_id):
        return {'status': 'no_pending_allocation'}
    kind = _resource_type(resource_id)
    if kind not in {'project', 'workspace'}:
        raise ValueError('Expected a Project or Workspace allocation')
    from uuid import UUID
    from management_portal.resources.directory.registrations import is_deleted
    request_id = str(UUID(request_id))
    if is_deleted(resource_id):
        raise ValueError('Retired identity cannot receive a cleanup loan')
    creation = get_resource_creation(resource_id)
    if (creation['scope_id'] != scope_id or not creation['completed'] or creation['aborted']
            or creation['resource_id'] != resource_id):
        raise ValueError('Current registration has no matching test creation')
    instruction, parameter = ('DeleteProject', 'project_id') if kind == 'project' else ('UnregisterResource', 'resource_id')
    permission = {'principal_id': principal, 'instruction': instruction, 'arguments': {parameter: resource_id}}

    def decision():
        result = check('CheckInstructionPermission', permission)
        if result.get('principal_id') != principal or type(result.get('allowed')) is not bool:
            raise ValueError('Unconfirmed test identity permission decision')
        return result

    result = decision()
    if not result['allowed']:
        missing = [r for r in result['requests'] if not r['allowed']]
        if (len(missing) != 1 or missing[0]['reason'] != 'no_permit' or missing[0]['resource'] != resource_id
                or missing[0]['action'] not in {instruction, '@admin'}):
            raise PermissionError('An exact cleanup permission cannot satisfy this decision')
        grant = {'principal_id': principal, 'resource_id': resource_id, 'a': missing[0]['action'],
                 'expires_in_seconds': 600}
        issue('CreateTemporaryCredential', grant,
              key=f"cleanup-loan:{request_id}")
        if not decision()['allowed']:
            raise PermissionError('Test identity still lacks its cleanup operation')
    return {'status': 'ready', **permission}
