"""Only explicit boolean continuation opts into the supplied previous round.

:module: lineage.team
"""
from types import SimpleNamespace

import pytest

from management_portal.society_service.family import tasks as family_tasks
from tests.support.family_router_script_test_support import MEMBERS, _call, _relay
from tests.support.family_tasks_test_support import charters, configured_family, future_creation_store, lineage  # noqa: F401
from tests.support.family_task_idempotency_test_support import real_family  # noqa: F401
from tests.support.isa_test_support import run


@pytest.mark.parametrize("scope", ["in", "out"])
@pytest.mark.parametrize("value", [True, False, "missing"])
def test_relay_preserves_positive_continuation_in_both_admission_paths(scope, value):
    packet = {"target": MEMBERS[1], "confidence": 95, "scope": scope}
    if value != "missing":
        packet["continue_previous"] = value
    outcome, calls = _relay(packet)
    assert outcome.status == "succeeded"
    if scope == 'out':
        assert [n for n, _ in calls] == ['CheckRelayTarget', 'DeliverMessage']
        notice = _call(calls, 'DeliverMessage')
        import json
        facts = json.loads(notice['message']['content_parts'][0]['text'].split('Router 输出：', 1)[1])
        assert facts == packet
        assert outcome.outputs['state'] == 'waiting_for_steward'
        return
    relayed = _call(calls, "RelayMessage")
    if value is True:
        assert relayed["continue_previous"] is True
    else:
        assert "continue_previous" not in relayed
    assert "scope_gap" not in relayed


@pytest.mark.parametrize("value", ["true", "false", 1, 0, None, [], {}])
def test_invalid_packet_continuation_fails_before_delivery(value):
    outcome, calls = _relay({"target": MEMBERS[0], "confidence": 95, "continue_previous": value})
    assert outcome.status == "failed"
    assert [name for name, _ in calls] == ["DeliverMessage"]
    assert "continue_previous" in calls[0][1]['message']['content_parts'][0]['text']


def test_notice_cannot_opt_into_continuation():
    outcome, calls = _relay({"disposition": "notice", "continue_previous": True})
    assert outcome.status == "failed" and calls == []


@pytest.mark.parametrize("value", [True, False, None])
def test_isa_forwards_only_boolean_positive(monkeypatch, value):
    from management_portal.society_service import relay_domain
    from management_portal.society_service.isa.conversation import relay_message
    received = []
    monkeypatch.setattr(relay_domain, "relay_message", lambda *args, **kwargs: received.append(kwargs) or {})
    arguments = {"resident_id": "facade", "message_id": "message", "member_id": "member",
                 "continue_previous": value}
    relay_message(SimpleNamespace(argument=arguments.get, caller="router"))
    assert received[0]["continue_previous"] is (value is True)


@pytest.mark.parametrize("flag", ["notice", "reassign"])
@pytest.mark.parametrize("value", [True, False])
def test_isa_disallows_continuation_parameter_for_notice_or_reassign(real_family, monkeypatch, flag, value):
    from management_portal.society_service.family import facade as family_facade, reassign as family_reassign
    _, block = real_family
    family = block['family']
    calls = []
    monkeypatch.setattr(family_facade, 'keep_notice', lambda *a, **k: calls.append('notice') or {'status': 'kept'})
    monkeypatch.setattr(family_reassign, 'reassign_request', lambda *a, **k: calls.append('reassign') or {'status': 'reassigned'})
    arguments = {'resident_id': family['facade'], 'message_id': 'msg_0123456789abcdef',
                 flag: True, 'continue_previous': value}
    if flag == 'reassign':
        arguments['member_id'] = family['members'][0]
    result = run('RelayMessage', arguments, actor=family['router'])
    if value:
        assert result.status == 'failed' and 'continue_previous' in result.error['message']
        assert calls == []
    else:
        result.raise_for_error()
        assert calls == [flag]  # Explicit false does not opt into continuation.


@pytest.mark.parametrize("value", ["", "true", 1, [], {}])
def test_isa_rejects_non_boolean_values(real_family, monkeypatch, value):
    from management_portal.society_service import relay_domain
    _, block = real_family
    family = block['family']
    monkeypatch.setattr(relay_domain, 'relay_message', lambda *a, **k: pytest.fail('invalid boolean reached owner'))
    result = run('RelayMessage', {'resident_id': family['facade'], 'message_id': 'msg_0123456789abcdef',
                                'member_id': family['members'][0], 'continue_previous': value}, actor=family['router'])
    assert result.status == 'failed' and 'continue_previous' in result.error['message']


def test_old_default_migrates_but_custom_route_guide_and_prompt_survive():
    assert family_tasks.saved_fields("route", {"guide": family_tasks._PRE_CONTINUATION_ROUTE_GUIDE}) == {}
    assert family_tasks.saved_fields("route", {"guide": family_tasks._PRE_ON_DEMAND_ROUTE_GUIDE}) == {}
    custom = {"guide": "用户定制", "prompt": "自定义任务 ${facts}"}
    assert family_tasks.saved_fields("route", custom) == custom


def test_custom_and_already_running_router_follow_versioned_guide(monkeypatch, tmp_path):
    from management_portal.society_service.resident import record_domain as resident_record_domain
    record = {"family": {"role": "router"}, "lineage_id": "lineage_test"}
    block = {"id": "fbi_test", "family": {"title": "团队", "facade": "resident_test"}}
    entry = {**family_tasks.defaults("route")["route"], "guide": "自定义路由指南",
             "prompt": "自定义任务 ${facts} ${guide_path} ${guide_version}"}
    monkeypatch.setattr(family_tasks, "_guide_family", lambda _: ({}, block))
    monkeypatch.setattr(family_tasks, "configured", lambda *_: {"route": entry})
    monkeypatch.setattr(resident_record_domain, "resident_owned_workspace_path", lambda _: tmp_path)
    guide = family_tasks.guide(record)[2]
    prompt = family_tasks.render(record, "route", {"previous_round": None})
    assert "自定义路由指南" in guide
    assert family_tasks.ROUTER_CONTINUATION_CONTRACT in guide
    assert family_tasks.ROUTER_FACTS_CONTRACT in guide
    assert family_tasks.ROUTER_CONTINUATION_CONTRACT not in prompt
    assert family_tasks.ROUTER_FACTS_CONTRACT not in prompt
    assert "previous_round" not in prompt
    assert "指南版本变化" in prompt and "family-work-guide.md" in prompt
    old_version = family_tasks.guide(record)[1]
    entry["guide"] = "变更后的自定义指南"
    assert family_tasks.guide(record)[1] != old_version
    assert family_tasks.guide(record)[1] in family_tasks.render(record, "route", {})
    entry["prompt"] = "自定义任务 ${facts}"
    compact = family_tasks.render(record, "route", {})
    assert "family-work-guide.md" in compact and family_tasks.guide(record)[1] in compact
