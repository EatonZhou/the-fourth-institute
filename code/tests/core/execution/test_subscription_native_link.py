"""Subscription identity persists independently of stateless binding/runtime data.

:module: platform.core
"""
from dataclasses import replace
import pytest

from management_common.json_columns import json_value
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.agent_data.data_projection import AgentDataProjector
from management_portal.execution.contracts import SessionOptions
from tests.support.agent_data_projection_test_support import _turn_request, _runtime_session, _invocation


def links(store, execution_id):
    with store.database.connect() as c:
        return [json_value(r['data_json']) for r in c.execute(
            "SELECT r.value->'data' AS data_json FROM executions e, LATERAL jsonb_each(e.subscription_native_link) r "
            "WHERE e.execution_id=%s ORDER BY r.key", (execution_id,))]


def setup(monkeypatch, provider='codex', kind='subscription_login', mode='stateless'):
    from management_portal.execution.accounts import registrations as account_registrations
    calls=[]
    def registrations(name):
        calls.append(name)
        return [{'kind':kind,'account_id':'subscription','route_id':'selected'}]
    monkeypatch.setattr(account_registrations,'registrations',registrations)
    request=replace(_turn_request('agent_native_link'),provider=provider,
                    session=SessionOptions(mode=mode,backend_route_id='selected'))
    session=replace(_runtime_session(request,''),mode=mode,backend_route_id='selected')
    store=AgentDataStore();projector=AgentDataProjector(store)
    projector.begin(request,session)
    projector.observe_invocation(request.execution_id,_invocation(request,session))
    return store,projector,request,calls


@pytest.mark.parametrize('provider',['codex','claude','kimi','antigravity'])
def test_subscription_native_identity_survives_stateless_isolation(monkeypatch,provider):
    store,projector,request,calls=setup(monkeypatch,provider)
    for _ in range(10):
        projector.observe_runtime_event(request.execution_id,'provider_input_bound',
            {'provider':provider,'turn_id':'native-turn','backend_session_id':'native-session',
             'backend_route_id':'selected'})
    projector.complete(execution_id=request.execution_id,backend_session_id='native-session',
        backend_route_id='selected',turn_id='native-turn',usage={'total_tokens':10})
    projector.discard(request.execution_id)
    facts=links(store,request.execution_id)
    assert len(facts)==1
    assert facts[0]['native_session_id']=='native-session' and facts[0]['native_turn_id']=='native-turn'
    assert facts[0]['account_id']=='subscription' and facts[0]['identity_status']=='observed'
    assert set(facts[0]['raw_locator'])=={'account_id','native_session_id'}
    assert len(calls)==1
    with store.database.connect() as c:
        row=c.execute('SELECT p.backend_session_id FROM executions e JOIN provider_sessions p '
                      'USING(provider_session_ref) WHERE e.execution_id=%s',(request.execution_id,)).fetchone()
    assert row['backend_session_id']==request.execution_id


@pytest.mark.parametrize('kind',['api_profile','service'])
def test_non_subscription_accounts_do_not_gain_new_link_facts(monkeypatch,kind):
    store,projector,request,calls=setup(monkeypatch,kind=kind)
    projector.complete(execution_id=request.execution_id,backend_session_id='native-session',
        backend_route_id='selected',turn_id='turn')
    assert links(store,request.execution_id)==[]


def test_missing_native_id_is_explicit_not_a_fake_execution_session(monkeypatch):
    store,projector,request,calls=setup(monkeypatch)
    projector.complete(execution_id=request.execution_id,backend_session_id='',
        backend_route_id='selected',turn_id='turn')
    fact,=links(store,request.execution_id)
    assert fact['identity_status']=='unavailable' and fact['native_session_id']==''


def test_replayed_completion_is_idempotent_without_in_memory_projection(monkeypatch):
    store,projector,request,calls=setup(monkeypatch)
    values=dict(execution_id=request.execution_id,provider='codex',account_id='subscription',
                backend_route_id='selected',native_session_id='native-session',native_turn_id='turn')
    first=store.record_subscription_native_link(**values)
    assert store.record_subscription_native_link(**values)==first
    assert len(links(store,request.execution_id))==1


def test_write_failure_is_not_silently_cached_as_a_saved_link(monkeypatch):
    store,projector,request,calls=setup(monkeypatch)
    original=store.record_subscription_native_link
    def fail(**identity):
        raise RuntimeError('audit write failed')
    monkeypatch.setattr(store,'record_subscription_native_link',fail)
    details={'provider':'codex','turn_id':'turn','backend_session_id':'native-session','backend_route_id':'selected'}
    with pytest.raises(RuntimeError,match='audit write failed'):
        projector.observe_runtime_event(request.execution_id,'provider_input_bound',details)
    monkeypatch.setattr(store,'record_subscription_native_link',original)
    projector.observe_runtime_event(request.execution_id,'provider_input_bound',details)
    assert len(links(store,request.execution_id))==1


def test_non_subscription_backend_does_not_even_load_subscription_registration(monkeypatch):
    store,projector,request,calls=setup(monkeypatch,provider='dsh',kind='api_profile')
    projector.complete(execution_id=request.execution_id,backend_session_id='dsh-native',
        backend_route_id='selected',turn_id='turn')
    assert calls==[] and links(store,request.execution_id)==[]


@pytest.mark.parametrize('mode', ['persistent', 'stateless'])
def test_cancel_cleanup_keeps_observed_native_identity_not_start_snapshot(monkeypatch, mode):
    store, projector, request, calls = setup(monkeypatch, mode=mode)
    projection = projector._active[request.execution_id]
    # The immutable starting snapshot can carry an account alias/old session.
    projection.session = replace(projection.session, mode=mode,
        backend_session_id='starting-session' if mode == 'stateless' else 'actual-session',
        backend_route_id='subscription')
    projector.observe_runtime_event(request.execution_id, 'provider_input_bound', {
        'provider': 'codex', 'turn_id': 'actual-turn',
        'backend_session_id': 'actual-session', 'backend_route_id': 'selected'})
    projector.discard(request.execution_id)
    fact, = links(store, request.execution_id)
    assert (fact['native_session_id'], fact['native_turn_id'], fact['backend_route_id']) == (
        'actual-session', 'actual-turn', 'selected')
    projector.discard(request.execution_id)
    assert links(store, request.execution_id) == [fact]


@pytest.mark.parametrize('field', ['provider', 'account_id', 'backend_route_id', 'native_session_id', 'native_turn_id'])
def test_auxiliary_identity_conflict_preserves_first_record_without_aborting(monkeypatch, field):
    store, projector, request, calls = setup(monkeypatch)
    values = dict(execution_id=request.execution_id, provider='codex', account_id='subscription',
        backend_route_id='selected', native_session_id='actual-session', native_turn_id='actual-turn')
    store.record_subscription_native_link(**values)
    conflict = {**values, field:'different'}
    store.record_subscription_native_link(**conflict)
    fact, = links(store, request.execution_id)
    assert all(fact[key] == values[key] for key in values)
    assert fact['identity_status'] == 'incomplete'
    assert fact['conflict_fields'] == [field]
    assert fact['raw_locator'] == {'account_id':'subscription', 'native_session_id':'actual-session'}
    store.record_subscription_native_link(**conflict)
    store.record_subscription_native_link(**values)
    assert links(store, request.execution_id) == [fact]


@pytest.mark.parametrize("method", ["bind_execution_provider_session", "record_input_acceptance"])
def test_acceptance_is_cached_only_after_commit(monkeypatch, method):
    store, projector, request, _ = setup(monkeypatch, mode="persistent")
    attempts = []
    original = getattr(store, method)

    def retry(*args, **kwargs):
        attempts.append(args)
        if len(attempts) == 1:
            raise RuntimeError("transient failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(store, method, retry)
    details = {"backend_session_id": "session", "backend_route_id": "selected", "turn_id": "first"}
    with pytest.raises(RuntimeError, match="transient failure"):
        projector.observe_runtime_event(request.execution_id, "provider_input_bound", details)
    for _ in range(5):
        projector.observe_runtime_event(request.execution_id, "provider_input_bound", details)
    assert len(attempts) == 2
    execution = store.execution(request.execution_id)
    assert execution["provider_session_ref"] and execution["provider_turn_id"] == "first"
    projector.observe(provider="codex", backend_route_id="selected", backend_session_id="other-session",
                      execution_id=request.execution_id, event={"method": "turn/started",
                      "params": {"turn": {"id": "successor"}}})
    assert store.execution(request.execution_id) == execution


def test_single_accepted_turn_survives_replay_and_rejects_successor(monkeypatch):
    store, projector, request, calls = setup(monkeypatch, mode='persistent')
    details = {'provider':'codex', 'backend_session_id':'same-session', 'backend_route_id':'selected'}
    for _ in range(2):
        projector.observe_runtime_event(request.execution_id, 'provider_input_bound', {**details, 'turn_id':'first-turn'})
    with pytest.raises(ValueError, match='different Provider turn'):
        projector.observe_runtime_event(request.execution_id, 'provider_input_bound', {**details, 'turn_id':'continued-turn'})
    projector.complete(execution_id=request.execution_id, backend_session_id='same-session',
                       backend_route_id='selected', turn_id='first-turn')
    projector.discard(request.execution_id)
    fact, = links(store, request.execution_id)
    assert fact['native_session_id'] == 'same-session'
    assert fact['native_turn_id'] == 'first-turn'
    assert fact.get('native_turn_ids', ['first-turn']) == ['first-turn']
    values = dict(execution_id=request.execution_id, provider='codex', account_id='subscription',
                  backend_route_id='selected', native_session_id='same-session', native_turn_id='continued-turn')
    store.record_subscription_native_link(**values)
    store.record_subscription_native_link(**{**values, 'native_turn_id':'unaccepted-turn'})
    for field in ['provider', 'account_id', 'backend_route_id', 'native_session_id']:
        store.record_subscription_native_link(**{**values, field:'different'}, accepted_turn=True)
    current, = links(store, request.execution_id)
    assert all(current[k] == v for k, v in fact.items() if k != 'identity_status')
    assert current['identity_status'] == 'incomplete'
    assert set(current['conflict_fields']) == {'provider','account_id','backend_route_id','native_session_id','native_turn_id'}


def test_first_provider_mismatch_does_not_change_execution_provider(monkeypatch):
    store, projector, request, calls = setup(monkeypatch)
    store.record_subscription_native_link(execution_id=request.execution_id, provider='different',
        account_id='subscription', backend_route_id='selected', native_session_id='native', native_turn_id='turn')
    fact, = links(store, request.execution_id)
    assert fact['identity_status'] == 'incomplete'
    assert fact['conflict_fields'] == ['provider']
    with store.database.read() as c:
        row = c.execute('SELECT provider FROM executions WHERE execution_id=%s', (request.execution_id,)).fetchone()
    assert row['provider'] == request.provider


def test_turn_acceptance_retries_a_failed_write_during_cleanup(monkeypatch):
    store, projector, request, calls = setup(monkeypatch, mode='persistent')
    details = {'backend_session_id':'same-session', 'backend_route_id':'selected'}
    original = store.record_subscription_native_link
    def fail(**kwargs):
        raise RuntimeError('temporary write failure')
    monkeypatch.setattr(store, 'record_subscription_native_link', fail)
    with pytest.raises(RuntimeError):
        projector.observe_runtime_event(request.execution_id, 'provider_input_bound', {**details, 'turn_id':'continued-turn'})
    monkeypatch.setattr(store, 'record_subscription_native_link', original)
    projector.discard(request.execution_id)
    fact, = links(store, request.execution_id)
    assert fact['native_turn_id'] == 'continued-turn'


def test_cancel_cleanup_retries_failed_native_write_with_observed_route(monkeypatch):
    store, projector, request, calls = setup(monkeypatch)
    projection = projector._active[request.execution_id]
    projection.session = replace(projection.session, backend_route_id='subscription')
    original = store.record_subscription_native_link
    def fail(**kwargs):
        raise RuntimeError('audit write failed')
    monkeypatch.setattr(store, 'record_subscription_native_link', fail)
    with pytest.raises(RuntimeError, match='audit write failed'):
        projector.observe_runtime_event(request.execution_id, 'provider_input_bound', {
            'turn_id':'actual-turn', 'backend_session_id':'actual-session', 'backend_route_id':'selected'})
    assert projection.native_link_signature is None
    monkeypatch.setattr(store, 'record_subscription_native_link', original)
    projector.discard(request.execution_id)
    fact, = links(store, request.execution_id)
    assert fact['backend_route_id'] == 'selected'


def test_write_replay_and_reads_preserve_historical_link_keys(monkeypatch):
    from management_portal.execution.agent_data.record_values import json_document
    from scripts.provider_usage_provenance import recover_native_sessions

    store, _, request, _ = setup(monkeypatch)
    eid = request.execution_id
    canonical = "subscription_native_link:" + eid
    legacy = ["subscription_native_link:" + char * 64 for char in "abcd"]
    archived = {}
    for key, (provider, session, turn) in zip(legacy, [
        ("codex", "original", ""), ("codex", "original", "first"),
        ("claude", "another-provider", "other"), ("codex", "", ""),
    ]):
        archived[key] = {
            "agent_id": request.agent_id, "session_ref": "", "created_at": "2026-10-01T00:00:00Z",
            "data": {"execution_id": eid, "provider": provider, "native_session_id": session,
                     "native_turn_id": turn, "requested_model": "archived-model"},
        }
    with store.database.transaction() as c:
        c.execute("UPDATE executions SET subscription_native_link=%s WHERE execution_id=%s",
                  (json_document(archived), eid))
    def audit():
        execution = {"execution_id": eid, "provider": "codex"}
        with store.database.read() as c:
            recover_native_sessions(c, [execution])
        return execution
    assert audit()["native_session_id"] == "original"
    for key, entry in archived.items():
        assert store.operation_record(key) == entry["data"]
    with pytest.raises(KeyError):
        store.operation_record(canonical)
    kwargs = dict(execution_id=eid, provider="codex", account_id="subscription", backend_route_id="selected",
                  native_session_id="second", native_turn_id="new-turn", accepted_turn=True)
    assert store.record_subscription_native_link(**kwargs) == canonical
    def stored():
        with store.database.read() as c:
            return c.execute("SELECT subscription_native_link,xmin::text FROM executions WHERE execution_id=%s",
                             (eid,)).fetchone()
    before = stored()
    store.record_subscription_native_link(**kwargs)
    assert stored() == before
    store.record_subscription_native_link(**{**kwargs, "native_turn_id": "continued"})
    assert store.operation_record(canonical)["native_turn_ids"] == ["new-turn", "continued"]
    result = audit()
    assert result["native_link_conflict"] and "native_session_id" not in result
    entries = stored()["subscription_native_link"]
    assert set(entries) == set(archived) | {canonical}
    assert {key: entries[key] for key in archived} == archived
    assert entries[canonical]["created_at"] == before["subscription_native_link"][canonical]["created_at"]
