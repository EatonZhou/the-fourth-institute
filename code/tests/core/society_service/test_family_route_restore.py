"""Explicit failed facade recovery preserves identity and ordinary delivery admission.

:module: lineage.team
:design: decision_b77fde81e7a0
"""
from tests.support.family_route_restore_test_support import _requeue, failed_route
from types import SimpleNamespace

import pytest

from management_portal.society_service.family import facade as family_facade, recovery as family_recovery; from management_portal.society_service.lineage import message_events as lineage_message_events; from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
from management_portal.society_service.resident.record_domain import find_resident
from management_portal.society_service.domain_ports import execution_port
from tests.support.isa_test_support import run
from tests.support.family_recovery_test_support import _send, _record
from tests.support.family_reassign_test_support import family, delivery_resident, future_creation_store
from tests.support.family_quota_test_support import quota_family, team, owners, ACTOR  # noqa: F401






def _relay(family, root, *, actor="sample_admin", **extra):
    return run("RelayMessage", {"resident_id": family["facade"], "message_id": root,
        "member_id": family["right"], "reason": "Router 复核已核定目标", **extra}, actor=actor)


def _events(repo, facade, root):
    return [e for e in repo.events_after(facade, 0)['events']
            if (e['payload'].get('input_state') or {}).get('message_id') == root]


def test_failed_route_can_be_kept_as_notice_without_reopening(family, failed_route):
    from management_portal.society_service.relay_domain import relay_message

    root, repo = failed_route
    facade = family["facade"]
    failure = repo.input_state(facade, root)
    for _ in range(2):
        result = relay_message(facade, root, "", "sample_admin", notice=True, reason="核定为结果告知")
        assert result["status"] == "kept"
    assert repo.input_state(facade, root) == failure
    assert not family_facade.relay_links(_record(family)).get(root)
    assert [n["message_id"] for n in family_facade.kept_notices(_record(family))].count(root) == 1


@pytest.mark.parametrize('envelope', ['current', 'legacy', 'empty'])
def test_failed_route_restores_original_once_with_failure_audit(family, failed_route, monkeypatch, envelope):
    from management_portal.society_service.family import chat_storage as family_chat_storage
    capture = family_chat_storage.capture
    if envelope != 'current':
        def older_owner(*args):
            policy = capture(*args)
            if envelope == 'empty':
                assert policy == {'muted_member_ids': [], 'solo_member_id': ''}
                return {}
            return {'excluded_member_ids': policy['muted_member_ids'], 'solo_member_id': policy['solo_member_id']}
        monkeypatch.setattr(family_chat_storage, 'capture', older_owner)
    root, repo = failed_route
    before = repo.message(family["facade"], root)
    failure = repo.input_state(family["facade"], root)
    before_events = _events(repo, family['facade'], root)
    queued = _requeue(family, root).raise_for_error()
    assert queued['requeued'] and queued['message_id'] == root and queued['status'] == 'queued'
    assert repo.input_state(family['facade'], root)['updated_at'] > failure['updated_at']
    assert _events(repo, family['facade'], root)[:-1] == before_events
    assert _events(repo, family['facade'], root)[-1]['payload']['routing_retry'] is True
    first = _relay(family, root).raise_for_error()
    assert first["status"] == "relayed"
    assert repo.message(family["facade"], root) == before
    delivered = repo.message(family["right"], first["message_id"])
    assert delivered["author_id"] == before["author_id"]
    assert delivered["content_parts"] == before["content_parts"]
    assert family_facade.relay_links(_record(family))[root]["message_id"] == first["message_id"]
    after_events = _events(repo, family['facade'], root)
    assert _requeue(family, root).raise_for_error()['status'] == 'relayed'
    second = _relay(family, root).raise_for_error()
    assert second["message_id"] == first["message_id"]
    assert _events(repo, family['facade'], root) == after_events
    assert sum(m["message_id"] == first["message_id"] for m in repo.input_states(family["right"])) == 1
    assert _relay(family, root, member_id=family["wrong"]).status == "failed"
    reassigned = run("RelayMessage", {"resident_id": family["facade"], "message_id": root,
        "member_id": family["wrong"], "reassign": True, "reason": "后续正常改派"}).raise_for_error()
    assert reassigned["status"] == "reassigned"
    assert run("RelayMessage", {"resident_id": family["facade"], "message_id": root,
        "member_id": family["wrong"]}).raise_for_error()["message_id"] == reassigned["message_id"]


@pytest.mark.parametrize('key', ['excluded_member_ids', 'muted_member_ids'])
def test_routing_envelope_compatibility_keeps_exclusion_guard(family, failed_route, monkeypatch, key):
    from management_portal.society_service.family import chat_storage as family_chat_storage
    root, repo = failed_route
    monkeypatch.setattr(family_chat_storage, 'capture', lambda *_: {key: [family['right']], 'solo_member_id': ''})
    _requeue(family, root).raise_for_error()
    assert _relay(family, root).status == 'failed'
    assert repo.input_state(family['facade'], root)['state'] == 'queued'
    assert not family_facade.relay_links(_record(family)).get(root)


def test_invalid_routing_envelope_is_not_treated_as_empty(family, failed_route, monkeypatch):
    from management_portal.society_service.family import chat_storage as family_chat_storage
    root, repo = failed_route
    monkeypatch.setattr(family_chat_storage, 'capture', lambda *_: {'muted_member_ids': 'invalid'})
    _requeue(family, root).raise_for_error()
    assert _relay(family, root).status == 'failed'
    assert repo.input_state(family['facade'], root)['state'] == 'queued'


@pytest.mark.parametrize("state", ["queued", "running", "completed", "cancelled"])
def test_recovery_never_restarts_other_states(family, monkeypatch, state):
    monkeypatch.setattr(execution_port, "service", lambda: SimpleNamespace(accounts=lambda: {"accounts": []}))
    root = _send(family, "不可重复执行")
    repo = resident_conversation_stream.get_repository()
    repo.set_input_state(family["facade"], root, state)
    before = _events(repo, family['facade'], root)
    result = _requeue(family, root)
    if state == "cancelled":
        assert result.status == 'failed' and result.error['code'] == 'instruction.conflict'
    else:
        assert result.raise_for_error()['status'] == state
        assert not result.raise_for_error().get('requeued')
    assert repo.input_state(family["facade"], root)["state"] == state
    assert not family_recovery.route_restorations(_record(family))
    assert root not in family_facade.relay_links(_record(family))
    assert _events(repo, family['facade'], root) == before


def test_saved_recovery_intent_survives_interruption_and_ignores_old_failure(family, failed_route, monkeypatch):
    from management_portal.society_service import outward_messages
    root, repo = failed_route
    def interrupted(*args, **kwargs):
        raise RuntimeError("interrupted after reopen")
    _requeue(family, root).raise_for_error()
    with monkeypatch.context() as patch:
        patch.setattr(outward_messages, "deliver_to_resident", interrupted)
        with pytest.raises(RuntimeError):
            _relay(family, root).raise_for_error()
    assert repo.input_state(family["facade"], root)["state"] == "queued"
    stale_route = run("RelayMessage", {"resident_id": family["facade"], "message_id": root,
        "member_id": family["wrong"]})
    assert stale_route.status == "failed"
    family_recovery.routing_failed({"occurred_at": repo.message(family["facade"], root)["created_at"],
        "payload": {"resident_id": family["facade"], "message_id": root}}, "旧 Router 失败")
    assert repo.input_state(family['facade'], root)['state'] == 'queued'
    retry = next(event for event in _events(repo, family['facade'], root) if event['payload'].get('routing_retry'))
    # A fast reopen can advance the receipt beyond the event writer's wall clock.
    arrival, = lineage_message_events.message_arrivals([{**retry, "occurred_at": repo.message(family["facade"], root)["created_at"]}])
    assert arrival["occurred_at"] == retry["payload"]["input_state"]["updated_at"]
    family_recovery.routing_failed({"occurred_at": arrival["occurred_at"],
        "payload": {"resident_id": family["facade"], "message_id": root}}, "本次 Router 失败")
    failed = repo.input_state(family["facade"], root)
    assert failed["state"] == "failed" and failed["error"]["message"] == "本次 Router 失败"
    assert _requeue(family, root).raise_for_error()["requeued"]
    assert _relay(family, root).raise_for_error()["status"] == "relayed"


def test_recovery_requires_authority_and_reason_before_reopening(family, failed_route, monkeypatch):
    from management_portal.society_service.resident import access as resident_access
    root, repo = failed_route
    before = _events(repo, family['facade'], root)
    with monkeypatch.context() as patch:
        patch.setattr(resident_access, 'can_manage', lambda *_: False)
        assert _requeue(family, root).status == 'failed'
    assert repo.input_state(family["facade"], root)["state"] == "failed"
    # Requeue owns only reopening. Routing flags/reasons cannot smuggle a
    # second action into this call, and the retired recover flag has no alias.
    for extra in ({'reason': ''}, {'reassign': True}, {'notice': True}):
        assert _requeue(family, root, **extra).status == 'failed'
    assert _relay(family, root, recover=True).status == 'failed'
    assert _events(repo, family['facade'], root) == before
    assert not family_recovery.route_restorations(_record(family))


def test_recovered_request_routes_once_despite_low_quota(quota_family):
    from management_portal.society_service.resident import input_queue_domain as resident_input_queue_domain
    from management_portal.society_service.family.definition import FAMILY_ROUTE_RELAY_SCRIPT
    from management_portal.society_service.lineage.effect_script import CallResult, Interpreter, parse
    f = quota_family
    repo = resident_conversation_stream.get_repository()
    # The shared quota fixture closes recipients to prevent provider work.
    # This route must first satisfy intake readiness to reach the quota branch.
    resident_input_queue_domain.commit_resident_intake_state(find_resident(f.member), 'open')
    repo.set_input_state(f.facade, f.message, "failed", error={"message": "Router failed"})
    run('RequeueMessage', {'resident_id': f.facade, 'message_id': f.message}, actor=ACTOR).raise_for_error()
    env = {'arguments': {'steward': f.steward, 'members': [f.member], 'threshold': 80},
           'event': {'id': 'event_1234567890abcdef', 'payload': {
               'input_business_ref': 'family-route/' + family_facade.relay_mark(f.facade, f.message)}},
           'packet': {'message': {'text': '已核定目标', 'data': {
               'target': f.member, 'scope': 'in', 'confidence': 90, 'continue_previous': False}}}}
    calls = []
    def execute(request):
        calls.append(request.instruction)
        return CallResult(True, run(request.instruction, request.arguments, actor=ACTOR).raise_for_error())
    def route():
        value = Interpreter(parse(FAMILY_ROUTE_RELAY_SCRIPT), env, execute).run()
        assert value.status == 'succeeded', value.error
        return value.outputs
    result = route()
    assert result["target"] == f.member
    link = family_facade.relay_links(find_resident(f.facade))[f.message]
    assert repo.message(f.member, link['message_id'])['author_id'] == ACTOR
    assert route() == result
    assert calls == ['CheckRelayTarget', 'RelayMessage'] * 2


def test_withdrawal_after_saved_recovery_intent_wins(family, failed_route, monkeypatch):
    from management_portal.society_service import outward_messages
    root, repo = failed_route
    def interrupted(*args, **kwargs):
        raise RuntimeError("interrupted")
    _requeue(family, root).raise_for_error()
    with monkeypatch.context() as patch:
        patch.setattr(outward_messages, "deliver_to_resident", interrupted)
        with pytest.raises(RuntimeError):
            _relay(family, root).raise_for_error()
    repo.set_input_state(family["facade"], root, "cancelled")
    assert _requeue(family, root).status == 'failed'
    assert _relay(family, root).raise_for_error()["status"] == "withdrawn"
    assert root not in family_facade.relay_links(_record(family))


def test_slow_recovery_keeps_request_ownership_but_releases_facade_state(family, failed_route, monkeypatch):
    """慢转交保留单消息归属，取消仍可取得门面短锁并提交，不重新领取自己。"""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from management_portal.society_service import invariant_locks, outward_messages; from management_portal.society_service.resident import record_domain as resident_record_domain
    root, repo = failed_route
    started, release = Event(), Event()

    real_deliver = outward_messages.deliver_to_resident
    def deliver(*args, **kwargs):
        started.set()
        assert release.wait(5)
        assert repo.input_state(family['facade'], root)['state'] == 'cancelled'
        return real_deliver(*args, **kwargs)

    def withdraw():
        with resident_record_domain.state_lock(family['facade']):
            repo.set_input_state(family['facade'], root, 'cancelled')

    _requeue(family, root).raise_for_error()
    monkeypatch.setattr(outward_messages, 'deliver_to_resident', deliver)
    with ThreadPoolExecutor(max_workers=2) as pool:
        recovery = pool.submit(_relay, family, root)
        try:
            assert started.wait(5)
            with invariant_locks.family_reassignment_lock(family['facade'], root) as owned:
                assert not owned
            pool.submit(withdraw).result(timeout=2)
        finally:
            release.set()
        result = recovery.result(timeout=5)
        # Cancellation after preflight is rejected by the real intake boundary.
        assert result.status == 'failed'
        assert result.error['message'] == 'Family 附件转交来源已撤回'
    assert root not in family_facade.relay_links(_record(family))
    assert repo.input_state(family['facade'], root)['state'] == 'cancelled'
    assert repo.input_states(family['right']) == []


def test_own_steward_can_recover_without_being_original_author(family, failed_route, monkeypatch):
    from management_portal.society_service.resident import access as resident_access
    root, repo = failed_route
    monkeypatch.setattr(family_facade, "is_own_steward", lambda facade, actor: actor == family["steward"])
    # Reopening explicitly requires manager authority; being a relay delegate
    # alone is insufficient. The permission engine's granted manager fact is
    # controlled here, while authorization and both ISA calls remain real.
    can_manage = resident_access.can_manage
    monkeypatch.setattr(resident_access, 'can_manage', lambda record, actor:
        actor == family['steward'] or can_manage(record, actor))
    _requeue(family, root, actor=family['steward']).raise_for_error()
    restored = _relay(family, root, actor=family['steward']).raise_for_error()
    assert restored["status"] == "relayed"
    assert repo.message(family["right"], restored["message_id"])["author_id"] == "sample_admin"
    assert repo.message(family['right'], restored['message_id'])['origin']['initiated_by']['id'] == family['steward']


def test_shipped_recovery_guides_upgrade_but_custom_guides_remain():
    from management_portal.society_service.family import tasks as family_tasks
    for trigger, previous in (("route_review", family_tasks._PRE_DIRECT_RECOVERY_ROUTE_REVIEW_GUIDE),
                              ("recovery", family_tasks._PRE_DIRECT_RECOVERY_GUIDE)):
        assert family_tasks.saved_fields(trigger, {"guide": previous}) == {}
        guide = family_tasks.TASKS[trigger][3]
        assert 'RequeueMessage' in guide and 'RelayMessage' in guide
        assert 'recover=true' not in guide and 'RelayFamilyMessage' not in guide
        assert family_tasks.saved_fields(trigger, {"guide": "custom"}) == {"guide": "custom"}
