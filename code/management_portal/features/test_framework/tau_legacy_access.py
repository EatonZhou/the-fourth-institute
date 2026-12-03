"""Read-only settlement when a legacy case saved readiness over its loan journal."""
from __future__ import annotations

import json
import re

from management_portal.hatg.contracts import InstructionError


def reconcile_readiness(root, scope_id, lifecycle, principal, instruction):
    canonical = root / 'fixture-workspace-grants.json'
    legacy = root / 'fixture-access.json'
    if canonical.exists() or canonical.is_symlink() or legacy.is_symlink() or not legacy.is_file():
        return None
    report = json.loads(legacy.read_text())
    if not isinstance(report, dict) or set(report) != {
            'workspace_id', 'principal_id', 'ready', 'checks', 'reason'}:
        return None  # Normal reader validates old journals and rejects foreign ones.
    wid = report['workspace_id']
    checks = report['checks']
    expected = ['UpdateWorkspaceFile', 'UnregisterResource']
    if (not isinstance(wid, str) or not re.fullmatch(r'workspace_[0-9a-f]{12}', wid)
            or report['principal_id'] != principal or report['ready'] is not True
            or not isinstance(checks, list) or len(checks) != len(expected)):
        raise ValueError('Unconfirmed legacy Workspace readiness report')
    for action, check in zip(expected, checks):
        if (not isinstance(check, dict) or check.get('instruction') != action
                or check.get('allowed') is not True or check.get('receipt_pending') is not False):
            raise ValueError('Incomplete legacy Workspace permission check')
    scope = lifecycle.scope(scope_id)
    if (not scope or scope['state'] not in {'closing', 'complete'} or scope['actor'] != principal
            or not lifecycle.owns(scope_id, wid) or lifecycle.pending(scope_id)):
        raise ValueError('Legacy Workspace is not a released allocation of this case')
    try:
        instruction('ResolveResource', {'address': wid})
    except InstructionError as error:
        if error.code != 'instruction.not_found' or error.details.get('reason') != 'object_not_found':
            raise
    else:
        raise ValueError('Legacy Workspace still resolves')
    listing = instruction('GetEffectivePermissions', {'principal_id': principal})
    loans = listing.get('temporary')
    if listing.get('principal_id') != principal or not isinstance(loans, list):
        raise ValueError('Legacy credential listing is incomplete')
    actors = lifecycle.actors(scope_id)
    for loan in loans:
        if not isinstance(loan, dict) or not all(loan.get(key) for key in (
                'credential_id', 'principal_id', 'issued_by', 'resource_id', 'direction')):
            raise ValueError('Incomplete temporary credential in legacy cleanup')
        if loan['direction'] not in {'issued', 'received'}:
            raise ValueError('Unknown temporary credential direction')
        if loan['direction'] == 'received' and (
                loan['issued_by'] in actors or lifecycle.owns(scope_id, loan['resource_id'])):
            raise ValueError('Case temporary permissions remain; original issuer receipts required')
    return {'workspace_id': wid, 'principal_id': principal, 'workspace_absent': True,
            'case_loans_absent': True, 'source': legacy.name}
