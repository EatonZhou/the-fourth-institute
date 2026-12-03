"""Reconcile an overwritten TAU loan journal only after the owners confirm release.

:module: platform.core
"""
import hashlib
import json

import pytest

from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope, record_allocation
from management_portal.features.test_framework.tau_legacy_access import reconcile_readiness
from management_portal.hatg.contracts import InstructionError


@pytest.mark.parametrize('condition', [
    'absent', 'live_workspace', 'permission_denied', 'active_loan', 'foreign_scope', 'pending',
])
def test_readiness_evidence_requires_resource_and_permission_owner_confirmation(tmp_path, condition):
    wid = 'workspace_123456789abc'
    actor = 'test-actor'
    store = LifecycleStore()
    scope = store.open(str(tmp_path.resolve()), actor=actor, run_id='test-run', case_id='test-case')
    assert scope == hashlib.sha256(str(tmp_path.resolve()).encode()).hexdigest()
    if condition != 'foreign_scope':
        with lifecycle_scope(scope, actor=actor):
            record_allocation(wid)
    store.request_close(scope)
    store.seal(scope)
    if condition != 'pending':
        store.released(scope, wid)
    report = {'workspace_id': wid, 'principal_id': actor, 'reason': '', 'ready': True,
              'checks': [{'instruction': action, 'receipt_pending': False, 'allowed': True}
                         for action in ('UpdateWorkspaceFile', 'UnregisterResource')]}
    journal = tmp_path / 'fixture-access.json'
    journal.write_text(json.dumps(report))
    calls = []

    def instruction(name, args):
        calls.append(name)
        if name == 'ResolveResource':
            assert args == {'address': wid}
            if condition == 'live_workspace':
                return {'resource': {'resource_id': wid}}
            reason = 'no_permit' if condition == 'permission_denied' else 'object_not_found'
            raise InstructionError('instruction.not_found', wid, details={'reason': reason})
        assert name == 'GetEffectivePermissions' and args == {'principal_id': actor}
        loan = {'direction': 'received', 'issued_by': 'controller', 'principal_id': actor,
                'credential_id': 'receipt', 'resource_id': wid}
        return {'principal_id': actor, 'temporary': [loan] if condition == 'active_loan' else []}

    if condition == 'absent':
        receipt = reconcile_readiness(tmp_path, scope, store, actor, instruction)
        assert receipt['workspace_absent'] and receipt['case_loans_absent']
        assert calls == ['ResolveResource', 'GetEffectivePermissions']
    else:
        with pytest.raises((ValueError, InstructionError)):
            reconcile_readiness(tmp_path, scope, store, actor, instruction)
    assert json.loads(journal.read_text()) == report
