"""TAU prerequisites use actual permissions and scoped execution facts.

:module: platform.core
"""
from tests.support.portal_asgi_test_support import post_browser_instruction
from copy import deepcopy
from unittest.mock import Mock
import json

import pytest

from management_portal.features.test_framework import tau_fixture_access as access
from management_portal.features.test_framework.tau_execution_prerequisites import prepare_execution_prerequisite, read_execution_prerequisite
from tests.support.permission_test_support import Fact, permissions  # noqa: F401
from tests.support.permission_management_test_support import attempt
from tests.support.tau_runtime_test_support import configured  # noqa: F401
from tests.support.lineage_lifecycle_test_support import future_creation_store, lineage, resident  # noqa: F401

W = 'workspace_0123456789ab'
OTHER = 'workspace_abcdefabcdef'
R = 'resident_0123456789ab'


def test_workspace_readiness_checks_instruction_mapping_not_action_alias(tmp_path):
    calls = []
    def check(name, arguments):
        assert name == 'CheckInstructionPermission'
        calls.append(arguments)
        # A leaf-node grant alone can be unrelated to an instruction's
        # current mapping. The actual unregister operation remains denied.
        allowed = 'a' in arguments or arguments.get('instruction') == 'UpdateWorkspaceFile'
        return {'principal_id': 'test-actor', 'allowed': allowed,
                'requests': [{'action': 'UnregisterResource', 'resource': W,
                              'allowed': allowed, 'reason': 'permitted' if allowed else 'no_permit'}]}
    result = access.prepare_workspace_access(tmp_path, W, check=check)
    assert not result['ready']
    assert all('instruction' in call and 'a' not in call for call in calls)
    assert calls[0]['arguments'] == {'address': W + '/file/tau-access-probe.txt', 'content': ''}
    assert calls[1]['arguments'] == {'resource_id': W}
    assert result['checks'][1]['requests'][0]['reason'] == 'no_permit'


def test_workspace_leaf_loan_does_not_override_instruction_denial(tmp_path):
    issued = []
    def check(name, args):
        return {'principal_id': 'test-actor', 'allowed': args.get('instruction') == 'UpdateWorkspaceFile'}
    def issue(name, args, **kw):
        issued.append(args)
        return {**args, 'credential_id': 'exact-leaf-loan'}
    result = access.prepare_workspace_access(tmp_path, W, check=check, issue=issue)
    assert not result['ready']
    assert issued == [{'principal_id': 'test-actor', 'a': 'UnregisterResource',
                       'resource_id': W, 'expires_in_seconds': 3600}]


def test_workspace_loan_recheck_requires_explicit_boolean_decision(tmp_path):
    count = 0
    def check(name, args):
        nonlocal count
        count += 1
        return {'principal_id': 'test-actor', **({'allowed': False} if count == 1 else {})}
    def issue(name, args, **kw):
        return {**args, 'credential_id': 'exact-loan'}
    with pytest.raises(ValueError, match='no decision'):
        access.prepare_workspace_access(tmp_path, W, check=check, issue=issue)


def test_negative_access_fixture_uses_existing_protected_route(permissions, monkeypatch):
    from management_common.portal import network
    permissions.users("test-actor")
    monkeypatch.setattr(network, "read_settings", lambda: pytest.fail("private network read before denial"))
    status, error = post_browser_instruction("GetPortalNetworkSettings", {}, username="test-actor")
    assert status == 403 and error["code"] == "instruction.forbidden"


def test_runtime_open_intake_runs_with_stale_quota_gate(configured):
    from management_portal.features.test_framework import tau_runtime
    cfg = configured
    cfg.state.options['source']['account_id'] = cfg.assignment['backend_route_id']
    cfg.state.runtime['service_tier'] = cfg.assignment['runtime_options']['service_tier']
    cfg.state.conversation['execution_gate'] = {'state': 'waiting_quota', 'reason': 'quota_reserved',
        'account_id': cfg.assignment['backend_route_id']}
    assert tau_runtime.prepare_configuration(cfg.assignment, cancelled=lambda: False, emit=lambda _: None)['ready']
    cfg.restart.assert_not_called()


def test_workspace_binding_does_not_grant_mutation_and_fixture_loans_are_exact(permissions, tmp_path):
    permissions.users('controller', 'test-actor')
    permissions.place(Fact('workspace', W), Fact('workspace', OTHER))
    permissions.grant('controller', W, '@admin')
    permissions.grant('controller', OTHER, '@admin')
    recipient = lambda name, args, **kw: attempt(name, 'test-actor', args)
    issuer = lambda name, args, **kw: attempt(name, 'controller', args)
    assert not access.prepare_workspace_access(tmp_path, W, check=recipient)['ready']
    readiness = access.prepare_workspace_access(tmp_path, W, check=recipient, issue=issuer)
    assert readiness['ready']
    # Preserve loan ownership even when a case uses the old evidence name
    # for its public readiness report.
    (tmp_path / 'fixture-access.json').write_text(json.dumps(readiness))
    assert not permissions.holds('test-actor', '@admin', W)
    assert not permissions.holds('test-actor', 'UpdateWorkspaceFile', OTHER)
    assert permissions.holds('test-actor', 'UpdateWorkspaceFile', W)
    assert permissions.holds('test-actor', 'UnregisterResource', W)
    unrelated = issuer('CreateTemporaryCredential', {'principal_id': 'test-actor',
        'a': 'UpdateWorkspaceFile', 'resource_id': OTHER})['credential_id']
    assert len(access.release_workspace_access(tmp_path, instruction=recipient)) == 2
    assert not permissions.holds('test-actor', 'UpdateWorkspaceFile', W)
    assert not permissions.holds('test-actor', 'UnregisterResource', W)
    assert [loan['credential_id'] for loan in recipient(
        'GetEffectivePermissions', {'principal_id': 'test-actor'})['temporary']] == [unrelated]
    assert access.release_workspace_access(tmp_path, instruction=recipient) == []


def test_permission_denial_and_ambiguous_reply_keep_original_grant_request(permissions, tmp_path):
    permissions.users('controller', 'test-actor')
    permissions.place(Fact('workspace', W))
    recipient = lambda name, args, **kw: attempt(name, 'test-actor', args)
    issuer = lambda name, args, **kw: attempt(name, 'controller', args)
    with pytest.raises(PermissionError):
        access.prepare_workspace_access(tmp_path, W, check=recipient, issue=issuer)
    assert not permissions.holds('test-actor', 'UpdateWorkspaceFile', W)
    permissions.grant('controller', W, '@admin')
    keys = []
    def disconnected(name, args, **kw):
        keys.append(kw['key'])
        raise ConnectionError('reply unknown')
    for _ in range(2):
        with pytest.raises(ConnectionError):
            access.prepare_workspace_access(tmp_path, W, check=recipient, issue=disconnected)
    assert keys[0] == keys[1]
    with pytest.raises(RuntimeError, match='no receipt'):
        access.release_workspace_access(tmp_path, instruction=recipient)


def test_committed_permission_with_lost_reply_must_recover_receipt(permissions, tmp_path):
    permissions.users('controller', 'test-actor')
    permissions.place(Fact('workspace', W))
    permissions.grant('controller', W, '@admin')
    recipient = lambda name, args, **kw: attempt(name, 'test-actor', args)
    receipts, keys = {}, []
    def issuer(name, args, **kw):
        key = kw['key']; keys.append(key)
        if key not in receipts:
            receipts[key] = attempt(name, 'controller', args)
            raise ConnectionError('committed reply lost')
        return receipts[key]
    with pytest.raises(ConnectionError):
        access.prepare_workspace_access(tmp_path, W, check=recipient, issue=issuer)
    pending = access.prepare_workspace_access(tmp_path, W, check=recipient)
    assert not pending['ready'] and pending['reason'] == 'workspace_permission_receipt_pending'
    with pytest.raises(ConnectionError):
        access.prepare_workspace_access(tmp_path, W, check=recipient, issue=issuer)
    assert keys[0] == keys[1]
    assert access.prepare_workspace_access(tmp_path, W, check=recipient, issue=issuer)['ready']
    assert len(access.release_workspace_access(tmp_path, instruction=recipient)) == 2


@pytest.mark.parametrize('redacted', [False, True], ids=['path', 'redacted-path'])
def test_workspace_fixture_prepares_owned_allocation_before_background_reuse(tmp_path, monkeypatch, redacted):
    from management_common.resource.identity import get_resource_type_registry
    from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope
    from management_portal.resources.workspace.store import get_workspace_store
    from management_portal.features.test_framework import tau_fixture_paths, tau_workspace_fixture
    content = tau_fixture_paths.prepare_content(tmp_path)
    directory = content / 'engineering'; directory.mkdir()
    store = LifecycleStore()
    scope = store.open(str(tmp_path.resolve()), actor='test-actor', run_id='fixture-test', case_id='workspace')
    workspaces = get_workspace_store()
    keys = []
    with pytest.raises(ValueError, match='child of fixture_dir'):
        tau_workspace_fixture.prepare_workspace(tmp_path, content, R,
            instruction=lambda *a, **kw: pytest.fail('unexpected BindWorkspace'), wall_project=True)
    def bind(name, arguments, *, key):
        assert name == 'BindWorkspace' and arguments == {'resident_id': R, 'path': str(directory)}
        keys.append(key)
        with lifecycle_scope(scope, actor='test-actor'):
            wid = workspaces.for_path(str(directory), new_id=lambda: get_resource_type_registry().new_id('workspace'))
        if len(keys) == 1:
            raise ConnectionError('binding reply unknown')
        visible = {'exists': True, 'is_dir': True} if redacted else {'path': str(directory)}
        return {'binding': {'workspace_id': wid, **visible}}
    with pytest.raises(ConnectionError):
        tau_workspace_fixture.prepare_workspace(tmp_path, directory, R, instruction=bind, wall_project=True)
    receipt = tau_workspace_fixture.prepare_workspace(tmp_path, directory, R, instruction=bind, wall_project=True)
    assert len(store.pending(scope)) == 1 and store.owns(scope, receipt['workspace_id'])
    assert keys[0] == keys[1]
    # A later background worker reuses the registered path without allocating.
    assert workspaces.for_path(str(directory), new_id=lambda: pytest.fail('duplicate allocation')) == receipt['workspace_id']
    assert tau_workspace_fixture.prepare_workspace(tmp_path, directory, R, instruction=bind) == receipt
    with pytest.raises(ValueError, match='outside'):
        tau_workspace_fixture.prepare_workspace(tmp_path, tmp_path, R, instruction=bind)


def test_workspace_fixture_uses_real_bind_workspace_receipt(lineage, tmp_path):
    from management_portal.features.test_framework import tau_fixture_paths, tau_workspace_fixture
    from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope
    from tests.support.isa_test_support import ACTOR
    from management_portal.hatg import isa_client
    rid = resident(lineage, 'Fixture directory owner')
    directory = tau_fixture_paths.prepare_content(tmp_path) / 'project'; directory.mkdir()
    store = LifecycleStore()
    scope = store.open(str(tmp_path.resolve()), actor=ACTOR, run_id='fixture-isa', case_id='workspace')
    with lifecycle_scope(scope, actor=ACTOR):
        binding = tau_workspace_fixture.prepare_workspace(tmp_path, directory, rid,
            instruction=lambda name, args, **kw: isa_client.call(ACTOR, name, args, **kw))
    assert binding['path'] == str(directory)
    assert store.owns(scope, binding['workspace_id'])


def test_cleanup_keeps_files_when_permission_revocation_is_denied(tmp_path, monkeypatch):
    from management_portal.features.test_framework import tau_fixtures
    from management_portal.hatg import isa_client; from management_portal.features import registry as portal_features
    receipt = {'credential_id': 'permission_loan', 'principal_id': 'test-actor',
               'issued_by': 'controller', 'a': 'UpdateWorkspaceFile', 'resource_id': W}
    (tmp_path / 'fixture-access.json').write_text(json.dumps({
        'evidence_dir': str(tmp_path.resolve()), 'grants': [{'key': 'original', 'receipt': receipt}]}))
    sample = tmp_path / 'fixtures'; sample.mkdir()
    monkeypatch.setattr(portal_features, 'contributions', lambda _: [])
    def call(actor, name, args, **kw):
        assert actor == 'test-actor'
        if name == 'GetEffectivePermissions':
            assert args == {'principal_id': 'test-actor'}
            return {'principal_id': actor, 'temporary': [{**receipt, 'direction': 'received'}]}
        assert name == 'RevokeTemporaryCredential'
        assert args == {'credential_id': 'permission_loan'} and kw['key'] == 'original:revoke'
        raise PermissionError('still held')
    monkeypatch.setattr(isa_client, 'call', call)
    with pytest.raises(PermissionError, match='still held'):
        tau_fixtures.cleanup(tmp_path)
    assert sample.exists()


@pytest.mark.parametrize('override', [{'issued_by': 'another-issuer'}, {'principal_id': R},
                                      {'a': 'UnregisterResource'}, {'resource_id': OTHER}])
def test_workspace_cleanup_keeps_conflicting_credential_pending(tmp_path, override):
    receipt = {'credential_id': 'permission_loan', 'principal_id': 'test-actor',
               'issued_by': 'controller', 'a': 'UpdateWorkspaceFile', 'resource_id': W}
    journal = tmp_path / 'fixture-access.json'
    state = {'evidence_dir': str(tmp_path.resolve()), 'grants': [{'key': 'original', 'receipt': receipt}]}
    journal.write_text(json.dumps(state))

    def instruction(name, arguments, **kw):
        assert name == 'GetEffectivePermissions' and arguments == {'principal_id': 'test-actor'}
        return {'principal_id': 'test-actor', 'temporary': [{**receipt, **override}]}

    with pytest.raises(ValueError, match='does not match this fixture'):
        access.release_workspace_access(tmp_path, instruction=instruction)
    assert json.loads(journal.read_text()) == state


@pytest.fixture
def execution():
    state = {'intake_state': 'open', 'execution_gate': {
        'state': 'open', 'account_id': 'codex_fixture', 'override_enabled': True}}
    init = {'resident_id': R, 'status': 'not_required', 'initialization_id': ''}
    account = {'account_id': 'codex_fixture', 'quota_protection_enabled': True,
               'quota_reserve': {'status': 'reserved', 'automatic_paused': True, 'used_up': True}}
    def call(name, args):
        return deepcopy({
            'GetResident': {'resident': {'resident_id': R, 'account': 'codex_fixture'}},
            'GetResidentInitialization': init,
            'ListResidentStates': {'states': [{'resident_id': R, 'state': state}]},
            'ListProviderAccounts': {'accounts': [account]},
        }[name])
    return call, state, init, account


@pytest.mark.parametrize('required,actual,ready', [
    ('codex_fixture', 'codex_fixture', True),
    ('codex_other', 'codex_fixture', False),
    ('codex_fixture', 'codex_other', False),
    ('codex_fixture', None, False),
])
def test_constrained_business_recipient_requires_matching_account(execution, required, actual, ready):
    call, state, _, _ = execution
    state['execution_gate']['account_id'] = actual
    interact = Mock()
    result = prepare_execution_prerequisite(call, R, required_account_id=required, interact=interact)
    assert result['ready'] is ready
    if not ready:
        assert result['reason'] == 'required_account_mismatch'
    interact.assert_not_called()


def test_open_intake_allows_independent_context_with_stale_observation(execution):
    call, state, init, account = execution
    assert read_execution_prerequisite(call, R)['ready']
    result = read_execution_prerequisite(call, R, new_context=True)
    assert result['ready'] and result['scope'] == 'independent_context'
    account['quota_reserve'] = {'status': 'available', 'automatic_paused': False}
    assert read_execution_prerequisite(call, R, new_context=True)['ready']


def test_execution_prerequisite_accepts_only_matching_committed_instruction_receipts(execution):
    from management_portal.hatg.contracts import RESULT_SCHEMA

    call, _, _, account = execution
    account['quota_reserve'] = {'fresh': True, 'remaining': 5}

    def receipt(name, args):
        return {'schema': RESULT_SCHEMA, 'instruction': name, 'status': 'committed', 'result': call(name, args)}

    expected = read_execution_prerequisite(call, R, require_native_quota=True)
    assert expected['ready']
    assert read_execution_prerequisite(receipt, R, require_native_quota=True) == expected
    for invalid in ({'status': 'failed'}, {'instruction': 'GetResourceType'}, {'result': None}):
        with pytest.raises(ValueError):
            read_execution_prerequisite(lambda name, args: {**receipt(name, args), **invalid}, R)


@pytest.mark.parametrize('amount,fresh,expected', [
    (0.0, True, False), (-0.5, True, False), (None, True, False),
    (float('nan'), True, False), (True, True, False), (8.0, False, False),
    (8.0, True, True),
])
def test_api_balance_prerequisite_refreshes_original_account_before_recovery(
        execution, amount, fresh, expected):
    """API 执行门开放不替代原计费账号的新鲜可用余额。"""
    call, state, init, account = execution
    account['quota_reserve']['fresh'] = fresh
    account['balance'] = {'metric_kind': 'balance', 'status': 'ok', 'amount': amount}
    calls = []
    def api(name, args):
        calls.append((name, args))
        result = call(name, args)
        if name == 'GetResident':
            result['resident']['provider'] = 'provider_api'
        return result
    result = read_execution_prerequisite(api, R, require_api_availability=True)
    assert result['ready'] is expected
    assert ('ListProviderAccounts', {'account_id': 'codex_fixture', 'refresh': True}) in calls
    if not expected:
        assert result['reason'] == 'api_balance_unavailable'
        init.update(status='running', initialization_id='original-api-initialization')
        interact = Mock()
        assert not prepare_execution_prerequisite(api, R, require_api_availability=True, interact=interact)['ready']
        interact.assert_not_called()


@pytest.mark.parametrize('available,fresh,expected', [
    (True, True, True), (False, True, False), (None, True, False), (True, False, False),
])
def test_api_availability_only_accounts_keep_their_registered_billing_contract(
        execution, available, fresh, expected):
    """只提供可用性观察的 API 不被要求伪造货币余额或 Codex 额度。"""
    call, state, init, account = execution
    account['quota_reserve']['fresh'] = fresh
    account['balance'] = {'metric_kind': 'availability', 'status': 'ok', 'is_available': available}
    def api(name, args):
        result = call(name, args)
        if name == 'GetResident':
            result['resident']['provider'] = 'provider_api'
        return result
    result = read_execution_prerequisite(api, R, require_api_availability=True)
    assert result['ready'] is expected
    assert result['api_availability']['metric_kind'] == 'availability'
    assert 'native_quota' not in result


def test_no_credits_run_does_not_reuse_paid_session_override(execution):
    call, state, init, account = execution
    assert read_execution_prerequisite(call, R)['ready']
    calls = []
    def observe(name, args):
        calls.append((name, args))
        return call(name, args)
    result = prepare_execution_prerequisite(observe, R, require_native_quota=True)
    assert not result['ready'] and result['reason'] == 'native_quota_unavailable'
    assert state['execution_gate']['override_enabled'] is True
    assert ('ListProviderAccounts', {'account_id': 'codex_fixture', 'refresh': True}) in calls
    assert {name for name, _ in calls} <= {'GetResident', 'GetResidentInitialization',
                                          'ListResidentStates', 'ListProviderAccounts'}


@pytest.mark.parametrize('remaining,fresh,used_up,gate_open,expected', [
    (30.0, True, False, True, True),
    (1.0, True, False, True, True),
    (0.0, True, True, True, False),
    (30.0, False, False, True, False),
    (None, True, False, True, False),
    (True, True, False, True, False),
    (30.0, True, False, False, True),
])
def test_no_credits_run_requires_native_quota_with_open_intake(
        execution, remaining, fresh, used_up, gate_open, expected):
    call, state, init, account = execution
    account['quota_reserve'].update(remaining=remaining, fresh=fresh, used_up=used_up)
    if not gate_open:
        state['execution_gate'].update(state='closed', reason='binding_unavailable')
    result = read_execution_prerequisite(call, R, require_native_quota=True)
    assert result['ready'] is expected
    if remaining == 1.0 and not isinstance(remaining, bool):
        # The same intake state governs independent contexts.
        assert read_execution_prerequisite(call, R, new_context=True)['ready']


def test_no_credits_policy_survives_interaction_reread(execution):
    call, state, init, account = execution
    account['quota_reserve'].update(remaining=30.0, fresh=True, used_up=False)
    init.update(status='running', initialization_id='original-attempt')
    def finish_initialization(_request):
        init['status'] = 'completed'
        account['quota_reserve'].update(remaining=0.0, used_up=True)
        return {'ready': True, 'confirmed': True}
    callback = Mock(side_effect=finish_initialization)
    result = prepare_execution_prerequisite(call, R, require_native_quota=True, interact=callback)
    assert callback.call_count == 1
    assert not result['ready'] and result['reason'] == 'native_quota_unavailable'


def test_no_credits_policy_blocks_paid_initialization_before_interaction(execution):
    call, state, init, account = execution
    init.update(status='running', initialization_id='held-attempt')
    callback = Mock(return_value={'ready': True, 'confirmed': True})
    result = prepare_execution_prerequisite(call, R, require_native_quota=True, interact=callback)
    assert not result['ready'] and result['reason'] == 'native_quota_unavailable'
    assert result['recovery'] is None
    callback.assert_not_called()


@pytest.mark.parametrize('native_only', [False, True])
def test_family_facade_points_to_real_executor_checks_without_session_recovery(execution, native_only):
    call, state, init, account = execution
    account['quota_reserve'].update(remaining=70.0, fresh=True, used_up=False)
    calls = []
    def facade(name, args):
        calls.append(name)
        result = call(name, args)
        if name == 'GetResident':
            result['resident'].update(lineage_id='lineage_0123456789ab',
                family={'role': 'facade', 'family_id': 'fbi_0123456789ab'})
        return result
    state['execution_gate'] = {'state': 'open'}
    callback = Mock()
    result = prepare_execution_prerequisite(facade, R, require_native_quota=native_only, interact=callback)
    assert not result['ready'] and result['reason'] == 'family_facade_not_executing'
    assert result['recovery'] == {'instruction': 'GetLineage',
        'arguments': {'lineage_id': 'lineage_0123456789ab'}, 'scope': 'family_execution_members'}
    assert calls == ['GetResident']
    callback.assert_not_called()


def test_fork_initialization_and_human_interaction_require_authoritative_reread(execution):
    call, state, init, account = execution
    init.update(status='running', initialization_id='exact-attempt')
    callback = Mock(return_value={'ready': True, 'confirmed': True})
    result = prepare_execution_prerequisite(call, R, interact=callback)
    assert not result['ready']
    request = callback.call_args.args[0]['recovery']
    assert request['instruction'] == 'RetryResidentInitialization'
    assert request['arguments']['expected_initialization_id'] == 'exact-attempt'
    assert 'credits_consent' not in request['arguments']
    def actual_interaction(request):
        init['status'] = 'completed'
    assert prepare_execution_prerequisite(call, R, interact=actual_interaction)['ready']


@pytest.mark.parametrize('new_context', [False, True])
def test_closed_intake_cannot_recover_by_interaction(execution, new_context):
    call, state, init, _ = execution
    state['intake_state'] = 'closed'
    init['status'] = 'running'
    interact = Mock()
    result = prepare_execution_prerequisite(call, R, new_context=new_context, interact=interact)
    assert not result['ready'] and result['reason'] == 'intake_closed'
    assert result['recovery'] is None
    interact.assert_not_called()


def test_tau_configuration_does_not_restart_or_send_during_fork_initialization(configured):
    from management_portal.features.test_framework import tau_runtime
    from management_portal.features.test_framework.tau import CaseNotSent
    configured.state.options['initialization'] = {'status': 'running', 'initialization_id': 'held'}
    configured.state.options['source']['account_id'] = configured.assignment['backend_route_id']
    configured.state.runtime['service_tier'] = 'priority'
    assert not tau_runtime.resident_status(configured.assignment)['ready']
    assert tau_runtime.apply_configuration(configured.assignment)['status'] == 'initializing'
    with pytest.raises(CaseNotSent, match='RetryResidentInitialization'):
        tau_runtime.prepare_configuration(configured.assignment, cancelled=lambda: False, emit=lambda _: None)
    configured.restart.assert_not_called()


def test_home_document_preview_and_resume(lineage, tmp_path):
    from management_portal.features.test_framework import tau_fixture_paths, tau_workspace_fixture
    from management_portal.hatg import isa_client
    from management_portal.hatg.contracts import InstructionError
    from tests.support.isa_test_support import ACTOR
    from functools import partial

    owner = resident(lineage, 'Home fixture')
    call = partial(isa_client.call, ACTOR)
    tau_fixture_paths.prepare_content(tmp_path)
    fixture = tau_workspace_fixture.prepare_home_document(tmp_path, owner, instruction=call)
    target = {'address': fixture['address']}
    before = call('ReadResource', target)
    assert '第 80 段' in before['text']
    call('UpdateWorkspaceFile', {**target, 'content': '实际保存'}, version=before['version'])
    with pytest.raises(InstructionError) as conflict:
        call('UpdateWorkspaceFile', {**target, 'content': '过期修订'}, version=before['version'])
    assert conflict.value.code == 'instruction.version_conflict'
    assert tau_workspace_fixture.prepare_home_document(tmp_path, owner, instruction=call) == fixture
    assert call('ReadResource', target)['text'] == '实际保存'
    call('UnbindWorkspace', {'resident_id': owner, 'workspace_id': fixture['workspace_id']})
    call('UnregisterResource', {'resource_id': fixture['workspace_id']})
    with pytest.raises(InstructionError):
        call('ReadResource', target)


@pytest.mark.parametrize('rid,action,param', [(W, 'UnregisterResource', 'resource_id'),
                                              ('FixtureProject', 'DeleteProject', 'project_id')])
def test_cleanup_loan_bound_to_current_pending_creation(tmp_path, monkeypatch, rid, action, param):
    from uuid import uuid4
    from management_common.resource.lifecycle import LifecycleStore, record_allocation, lifecycle_scope
    from management_portal.resources import creation
    lifecycle = LifecycleStore()
    scope = lifecycle.open(str(tmp_path), actor='test-actor', run_id='test-run', case_id='case')
    with lifecycle_scope(scope, actor='test-actor'):
        record_allocation(rid)
    lifecycle.request_close(scope)
    owned = dict(scope_id='foreign', completed=True, aborted=False, resource_id=rid, operation_id='fixture')
    monkeypatch.setattr(creation, 'get_resource_creation', lambda rid: owned)
    issued = []
    def check(name, args):
        assert name == 'CheckInstructionPermission'
        assert args == {'principal_id': 'test-actor', 'instruction': action, 'arguments': {param: rid}}
        return {'principal_id': 'test-actor', 'allowed': bool(issued), 'requests': [
            {'action': '@admin', 'resource': rid, 'allowed': bool(issued), 'reason': 'no_permit'}]}
    def issue(name, args, *, key):
        assert name == 'CreateTemporaryCredential'
        issued.append(args)
    kwargs = dict(check=check, issue=issue, request_id=str(uuid4()))
    with pytest.raises(ValueError, match='matching test creation'):
        access.repair_pending_cleanup_access(scope, rid, **kwargs)
    owned['scope_id'] = scope
    assert access.repair_pending_cleanup_access(scope, rid, **kwargs)['status'] == 'ready'
    lifecycle.released(scope, rid)
    assert access.repair_pending_cleanup_access(scope, rid, **kwargs)['status'] == 'no_pending_allocation'
    assert issued == [{'principal_id': 'test-actor', 'resource_id': rid, 'a': '@admin', 'expires_in_seconds': 600}]
