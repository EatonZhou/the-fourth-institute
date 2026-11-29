"""Persistent Family roles read editable task contracts from their executing graph.

:module: lineage.team
:design: decision_44cf587c1721
"""
import copy
import json
from pathlib import Path

import pytest

from management_portal.society_service import (
    family_tasks,
    resident_input_queue_domain,
    resident_intake_domain,
)
from management_portal.society_service.resident_intake_domain import deliver_resident_message_content
from management_portal.society_service import resident_conversation_stream
from management_portal.society_service.resident_record_domain import find_resident as _find_resident
from management_portal.society_service.templates import familize
from management_portal.society_service import lineage_aggregate
from management_portal.society_service import family_task_dispatches
from tests.cases.isa_test_support import ACTOR, ok, run
from management_portal.society_service.family_definition import family_elements
from management_portal.society_service import family_roles
from tests.cases.test_family_familize import lineage, charters, future_creation_store, resident, graph  # noqa: F401
from tests.cases.test_resident_delivery_receipts import REAL_DELIVER_RESIDENT_INPUT


@pytest.fixture
def configured_family(lineage, charters):
    result = ok("Familize", {"lineage_id": lineage, "resident_ids": [resident(lineage, "A"), resident(lineage, "B")]})
    body = graph(lineage)
    block = next(b for b in body["function_blocks"] if b["id"] == result["family_id"])
    return body, block


def _task_duty(body, block, task):
    return next(d for role in family_roles.role_blocks(body, block)
                for d in family_roles.duties(body, role)
                if d['duty']['parameters'].get('family_task') == task)


def _edit_task(body, duty, **changes):
    return run('ApplyLineageChanges', {'lineage_id': body['lineage_id'],
        'function_block_id': duty['id'], 'operations': [], 'duty_changes': changes},
        version=graph(body['lineage_id'])['revision'])


@pytest.fixture
def legacy_family(lineage, charters):
    """Stored pre-role graph, for the still-supported legacy wire migration."""
    source = next(t for t in ok('ListTemplates')['templates'] if t.get('builtin_key') == 'family')
    recipe = {k: copy.deepcopy(source[k]) for k in ('kind', 'category', 'title', 'description', 'targets', 'parameters', 'body')}
    recipe['body'].pop('role_templates', None)
    saved = ok('CreateTemplate', {'template': recipe})['template']
    result = ok('ApplyTemplate', {'lineage_id': lineage, 'template_id': saved['template_id'],
        'target': {'kind': 'resident', 'resident_ids': [resident(lineage, 'Legacy A')]}})
    body = graph(lineage)
    block = next(b for b in body['function_blocks'] if b['id'] == result['family_id'])
    assert not block['family'].get('role_bindings')
    return body, block


def test_saved_guide_prompt_and_event_survive_roster_sync(configured_family, monkeypatch):
    body, block = configured_family
    ids = {e["key"]: e["id"] for e in family_elements(body, block)}
    duty = _task_duty(body, block, 'route')
    _edit_task(body, duty, prompt='自定义路由指南',
               task_prompt='定制任务 ${facts} 阅读 ${guide_path} ${guide_version}').raise_for_error()
    ok("ApplyLineageChanges", {"lineage_id": body["lineage_id"], "operations": [
        {"op": "update", "kind": "component", "id": ids["periodic_review"], "changes": {"config.interval_seconds": 7200}},
    ]})
    familize.sync_generated_structure(body["lineage_id"])
    current, current_block = family_tasks._guide_family(_find_resident(block["family"]["router"]))
    assert family_tasks.configured(current, current_block)["route"]["guide"] == "自定义路由指南"
    assert next(c for c in current["program"]["components"] if c["id"] == ids["periodic_review"])["config"]["interval_seconds"] == 7200
    target = _find_resident(block["family"]["router"])
    text = family_tasks.render(target, "route", {"message_id": "original"})
    assert text.startswith("定制任务") and "自定义路由指南" not in text
    path, _, content = family_tasks.guide(target)
    assert Path(path).read_text() == content and "自定义路由指南" in content
    ok("UpdateFamily", {"lineage_id": body["lineage_id"], "family_id": block["id"],
                        "review_interval_seconds": 3600})
    refreshed, _ = family_tasks._guide_family(target)
    assert next(c for c in refreshed["program"]["components"] if c["id"] == ids["periodic_review"])["config"]["interval_seconds"] == 3600


def _evaluate_task_effect(script, arguments, event, *, deliver_message, context_reader=None):
    from management_portal.society_service.lineage_effect_script import CallResult, Interpreter, parse

    def execute(call):
        if call.instruction == "GetRelayContext" and context_reader:
            return CallResult(True, context_reader(call.arguments))
        assert call.instruction == "DeliverMessage"
        return CallResult(True, deliver_message(call.arguments))

    result = Interpreter(parse(script), {"arguments": arguments, "event": event}, execute).run()
    assert result.status == "succeeded", result.error
    return result.outputs


def test_router_task_keeps_sender_original_media_and_request_binding(configured_family):
    from management_portal.society_service.family_definition import FAMILY_ROUTER_SCRIPT

    _, block = configured_family
    family = block["family"]
    mid = "msg_0123456789abcdef0123456789abcdef"
    message = resident_input_queue_domain.build_message("user", "本轮原文 ${facts}", ACTOR, message_id=mid)
    message["content_parts"].append({"type": "file", "resource_id": "file_original"})
    quote = {"message_id": "msg_00000000000000000000000000000012",
             "author_id": family["facade"], "text": "已修好，引用原文 ${facts}"}
    message["quote"] = quote
    repository = resident_conversation_stream.get_repository()
    repository.accept_user_message(family["facade"], message)
    repository.set_input_state(family["facade"], mid, "queued")
    deliveries = []
    routed = "msg_1123456789abcdef0123456789abcdef"
    event = {"id": "event_1234567890abcdef", "payload": {"resident_id": family["facade"],
             "message_id": mid, "relay_depth": 0}}

    def deliver(arguments):
        deliveries.append(arguments)
        return {"message_id": routed}

    output = _evaluate_task_effect(FAMILY_ROUTER_SCRIPT, family, event, deliver_message=deliver,
                                  context_reader=lambda arguments: ok("GetRelayContext", arguments))
    delivery, = deliveries
    assert output["request_message_id"] == routed
    assert delivery["resident_id"] == family["router"]
    assert delivery["business_ref"] == f"family-route/{family['facade']}/message/{mid}"
    text = delivery["message"]["content_parts"][0]["text"]
    _, separator, facts_json = text.partition("{")
    assert separator
    facts = json.loads(separator + facts_json)
    assert facts["sender"] == ACTOR and facts["message_id"] == mid
    assert facts["content"] == message["content_parts"]
    assert facts["quote"] == quote
    assert repository.message(family["facade"], mid)["quote"] == quote
    assert all(rid not in text for rid in [*family["members"], family["steward"]])
    assert "previous_round" not in facts and "routing" not in facts


def test_invalid_template_is_rejected_before_it_can_replace_current_task(configured_family):
    body, block = configured_family
    duty = _task_duty(body, block, 'route')
    before = graph(body['lineage_id'])
    result = _edit_task(body, duty, task_prompt='${unknown}')
    assert result.error['code'] == 'instruction.invalid_arguments'
    assert '仅支持' in result.error['message']
    assert graph(body['lineage_id']) == before


def test_resumed_facade_event_delivers_fresh_request_to_real_router(configured_family, monkeypatch):
    """冻结入口阻止路由；原生恢复后，新消息经 Effect 进入 Router 的真实输入队列。"""
    from management_portal.society_service import component_runtime, lineage_domain, lineage_program_runtime, resident_protocol
    monkeypatch.setattr(resident_protocol, 'deliver_resident_input', REAL_DELIVER_RESIDENT_INPUT)
    body, block = configured_family
    family = block['family']
    source = next(w['source'] for w in body['program']['wires']
                  if w['kind'] == 'watch' and w['target'] == family['facade'])
    config = next(c['config'] for c in body['program']['components'] if c['id'] == source)
    with lineage_program_runtime._runtime_transaction(body['lineage_id']) as runtime:
        runtime['event_sources'][source] = lineage_program_runtime._normalized_event_source({'paused': True})
    repository = resident_conversation_stream.get_repository()
    monkeypatch.setattr(resident_intake_domain, 'deliver_resident_message_content', deliver_resident_message_content)
    mid = ok('DeliverMessage', {'resident_id': family['facade'], 'message': {
        'content_parts': [{'type': 'text', 'text': '请修复预置开发团队'}]}})['message_id']
    blocked = lineage_domain.dispatch_message_arrival(body['lineage_id'], family['facade'], mid)
    assert not any(r['status'] == 'executed' for e in blocked['events'] for r in e.get('results', []))
    assert repository.input_states(family['router']) == []
    with lineage_program_runtime._runtime_transaction(body['lineage_id']) as runtime:
        component_runtime.update_pause_checkpoint(runtime['event_sources'][source], 'event_source', False, config)
    assert repository.input_states(family['router']) == []
    mid = ok('DeliverMessage', {'resident_id': family['facade'], 'message': {
        'content_parts': [{'type': 'text', 'text': '请修复预置开发团队，新请求'}]}}, key='after-repair')['message_id']
    outcome = lineage_domain.dispatch_message_arrival(body['lineage_id'], family['facade'], mid)
    assert outcome['status'] == 'dispatched', outcome
    assert [r['status'] for e in outcome['events'] for r in e['results']] == ['executed']
    received = repository.input_states(family['router'])
    assert len(received) == 1, received
    assert received[0]['state'] == 'queued'
    routed = repository.message(family['router'], received[0]['message_id'])
    assert routed['author_id'] == family['facade']
    assert '请修复预置开发团队' in json.dumps(routed, ensure_ascii=False)
    lineage_domain.dispatch_message_arrival(body['lineage_id'], family['facade'], mid)
    assert repository.input_states(family['router']) == received


@pytest.mark.parametrize("initial", ["queued", "cancelled"])
@pytest.mark.parametrize("delivery", ["restart", "terminal"])
def test_router_failure_closes_original_without_trigger_path(configured_family, monkeypatch, initial, delivery):
    from management_portal.society_service import family_recovery
    from management_portal.society_service import resident_protocol
    monkeypatch.setattr(resident_protocol, 'deliver_resident_input', REAL_DELIVER_RESIDENT_INPUT)
    _, block = configured_family
    family = block["family"]
    repository = resident_conversation_stream.get_repository()
    root = "msg_0123456789abcdef0123456789abcd01"
    original = resident_input_queue_domain.build_message("user", "请处理原请求", ACTOR, message_id=root)
    repository.accept_user_message(family["facade"], original)
    repository.set_input_state(family["facade"], root, "queued")
    monkeypatch.setattr(resident_intake_domain, "deliver_resident_message_content", deliver_resident_message_content)
    router = family["router"]
    # Admit the historical Router input through the real intake owner. The
    # retired DispatchFamilyTask ISA is not needed to recover its receipt.
    mid = "msg_0123456789abcdef0123456789abcd02"
    deliver_resident_message_content(router, family['facade'], '为原请求选择成员',
        message_id=mid, business_ref=f"family-route/{family['facade']}/message/{root}")
    # This failure belongs to an entered turn. Terminalizing an undelivered
    # Mailbox item removes that item; it cannot stand in for an executed input.
    accepted = repository.stored_message(router, mid)
    assert accepted['business_ref'] == f"family-route/{family['facade']}/message/{root}"
    assert accepted['author_id'] == family['facade']
    repository.commit_user_message(router, accepted)
    if initial == "cancelled":
        repository.set_input_state(family["facade"], root, "cancelled")
    repository.set_input_state(router, mid, "failed", error={"message": "Directory reserved"})
    # With no Trigger Path, the reference alone is not proof of ownership.
    family_recovery.route_task_failed(router, mid)
    assert repository.input_state(family['facade'], root)['state'] == initial
    # A surviving pre-cutover accepted receipt is the alternative authority.
    ok('UpdateSharedState', {'lineage_id': _find_resident(router)['lineage_id'],
        'key': f"family.{block['id']}.dispatch_receipts", 'value': {mid: {
            'message_id': mid, 'target_id': router, 'facade_id': family['facade'],
            'source_message_id': root, 'trigger': 'route', 'state': 'accepted'}}})
    from management_portal.society_service import family_task_receipts
    assert family_task_receipts.route_source(_find_resident(router)['lineage_id'], router, mid) == (family['facade'], root)
    assert repository.message_business_ref(router, mid) == f"family-route/{family['facade']}/message/{root}"
    if delivery == "restart":
        from datetime import datetime, timezone
        from management_portal.society_service import server

        server._lost_terminal_facts(datetime.now(timezone.utc).isoformat())
    else:
        from types import SimpleNamespace
        from management_portal.society_service.runtime.backend_adapter import LineageBackendRuntimeAdapter
        from management_portal.society_service.runtime.contracts import ResidentTerminalFact
        monkeypatch.setattr(LineageBackendRuntimeAdapter, "_backend", staticmethod(lambda: SimpleNamespace(
            handle_resident_message_terminal=lambda *a, **k: {},
            dispatch_resident_terminal_observers=lambda *a, **k: {})))
        LineageBackendRuntimeAdapter().consume_terminal(ResidentTerminalFact(
            resident_id=router, actor=ACTOR, message_id=mid, terminal_status="failed"))
    expected = "failed" if initial == "queued" else "cancelled"
    assert repository.input_state(family["facade"], root)["state"] == expected
    if expected == "failed":
        assert repository.input_state(family["facade"], root)["error"]["message"] == "Directory reserved"
    # Repeated consumption is harmless and cannot reopen a cancelled request.
    family_recovery.route_task_failed(router, mid)
    assert repository.input_state(family["facade"], root)["state"] == expected


def test_queue_task_preserves_actual_pressure_facts_without_bulk_context(configured_family):
    from management_portal.society_service.family_definition import FAMILY_QUEUE_NOTICE_SCRIPT

    _, block = configured_family
    family = block["family"]
    member = family["members"][0]
    event = {"id": "event_1234567890abcdef", "type": "resident.queue_pressure_exceeded",
             "subject_resident_id": member,
             "payload": {"pressure_value": 3, "member_summaries": "DO_NOT_INJECT"}}
    deliveries = []
    message_id = "msg_1123456789abcdef0123456789abcdef"

    def deliver(arguments):
        deliveries.append(arguments)
        return {"message_id": message_id}

    arguments = {**family, "family_tasks": {"queue": {"prompt": "处理队列压力", "guide": "核对等待输入"}}}
    output = _evaluate_task_effect(FAMILY_QUEUE_NOTICE_SCRIPT, arguments, event, deliver_message=deliver)
    delivery, = deliveries
    assert output == {"status": "requested", "message_id": message_id}
    assert delivery["resident_id"] == family["steward"]
    assert delivery["business_ref"] == "duty/family-queue"
    text = delivery["message"]["content_parts"][0]["text"]
    assert family["facade"] in text and member in text and "队列压力为 3" in text
    assert "处理队列压力" in text and "核对等待输入" in text
    assert "DO_NOT_INJECT" not in text


@pytest.mark.parametrize("trigger", ["review", "summary", "queue"])
def test_maintenance_dispatch_accepts_real_input_with_identity_only_admission(configured_family, monkeypatch, trigger):
    """维护职责经现行消息受理入口保存输入，不依赖已退役派发表。"""
    _, block = configured_family
    family = block['family']
    monkeypatch.setattr(resident_intake_domain, 'deliver_resident_message_content', deliver_resident_message_content)
    text = family_tasks.render(_find_resident(family['steward']), trigger, {})
    result = deliver_resident_message_content(family['steward'], family['facade'], text,
        business_ref='duty/family-' + trigger)
    repository = resident_conversation_stream.get_repository()
    message = repository.message(family['steward'], result['message_id'])
    assert message['author_id'] == family['facade']
    assert message['content_parts'] == [{'type': 'text', 'text': text}]
    assert repository.message_business_ref(family['steward'], result['message_id']) == 'duty/family-' + trigger
    assert repository.input_state(family['steward'], result['message_id'])['state'] in {'queued', 'running'}


def test_summary_repeated_notification_preserves_first_initiator(configured_family, monkeypatch):
    """重复投递同一维护消息保留第一次受理的完整信封。"""
    from management_common.operation_identity import operation_identity_scope
    from management_common.principal import OperationIdentity
    _, block = configured_family
    family = block['family']
    mid = 'msg_129c6e13c6668503136c9927dee976a3'
    text = family_tasks.render(_find_resident(family['steward']), 'summary', {})
    def deliver(initiator):
        with operation_identity_scope(OperationIdentity.for_actor(family['facade'], initiated_by=initiator)):
            return deliver_resident_message_content(family['steward'], family['facade'], text,
                business_ref='duty/family-work-summary', message_id=mid)
    first = deliver(family['steward'])
    repository = resident_conversation_stream.get_repository()
    original = copy.deepcopy(repository.message(family['steward'], mid))
    from management_portal.society_service.resident_message_contract import MessageIdentityConflict
    with pytest.raises(MessageIdentityConflict):
        deliver(family['facade'])
    assert repository.message(family['steward'], mid) == original
    again = deliver(family['steward'])
    assert again['message_id'] == first['message_id'] == mid
    assert repository.message(family['steward'], mid) == original
    assert original['origin']['initiated_by']['id'] == family['steward']


def test_legacy_summary_replay_preserves_original_guide_version(configured_family, monkeypatch):
    """历史已受理消息重放其原文；修改职责只改变后续新消息。"""
    body, block = configured_family
    family = block['family']
    target = _find_resident(family['steward'])
    mid = 'msg_70000000000000000000000000000077'
    text = family_tasks.render(target, 'summary', {})
    def deliver(message_id, content):
        return deliver_resident_message_content(family['steward'], family['facade'], content,
            business_ref='duty/family-work-summary', message_id=message_id)
    deliver(mid, text)
    repository = resident_conversation_stream.get_repository()
    original = copy.deepcopy(repository.message(family['steward'], mid))
    duty = _task_duty(body, block, 'summary')
    _edit_task(body, duty, prompt='Updated summary guide.').raise_for_error()
    assert deliver(mid, text)['message_id'] == mid
    assert repository.message(family['steward'], mid) == original
    new_text = family_tasks.render(target, 'summary', {})
    assert new_text != text
    newer = deliver('msg_70000000000000000000000000000078', new_text)
    assert repository.message(family['steward'], newer['message_id'])['content_parts'] == [{'type': 'text', 'text': new_text}]


@pytest.mark.parametrize("custom_guide,custom_prompt", [(False, False), (True, False), (False, True), (True, True)])
def test_queue_default_migration_preserves_each_edited_field(legacy_family, custom_guide, custom_prompt):
    body, block = legacy_family
    wire_id = next(e["id"] for e in block["elements"] if e.get("key") == "notify_member_queue")
    wire = next(w for w in body["program"]["wires"] if w["id"] == wire_id)
    profiles = copy.deepcopy(wire["config"]["invoke_profiles"])
    task = profiles["effect"]["arguments"]["family_tasks"]["value"]["queue"]
    task["guide"] = "自定义队列处理" if custom_guide else family_tasks._OLD_QUEUE_GUIDE
    task["prompt"] = "自定义任务 ${facts}" if custom_prompt else family_tasks._OLD_QUEUE_PROMPT
    expected = {"guide": task["guide"] if custom_guide else family_tasks.TASKS["queue"][3],
                "prompt": task["prompt"] if custom_prompt else family_tasks.defaults("notify_member_queue")["queue"]["prompt"]}
    ok("ApplyLineageChanges", {"lineage_id": body["lineage_id"], "operations": [
        {"op": "update", "kind": "wire", "id": wire_id, "changes": {"config.invoke_profiles": profiles}}]})
    familize.sync_generated_structure(body["lineage_id"])
    current, current_block = family_tasks._guide_family(_find_resident(block["family"]["steward"]))
    projected = family_tasks.configured(current, current_block)["queue"]
    stored = next(w for w in current["program"]["wires"] if w["id"] == wire_id)["config"]["invoke_profiles"]["effect"]["arguments"]["family_tasks"]["value"]["queue"]
    assert {k: projected[k] for k in expected} == expected
    assert {k: stored[k] for k in expected} == expected


@pytest.mark.parametrize("custom", [False, True])
def test_recovery_default_migration_preserves_edits(legacy_family, custom):
    body, block = legacy_family
    wire_id = next(e["id"] for e in block["elements"] if e.get("key") == "recheck_recovery")
    wire = next(w for w in body["program"]["wires"] if w["id"] == wire_id)
    profiles = copy.deepcopy(wire["config"]["invoke_profiles"])
    task = profiles["effect"]["arguments"]["family_tasks"]["value"]["recovery"]
    original = "人工编辑恢复指南" if custom else family_tasks._OLD_RECOVERY_GUIDE
    task["guide"] = original
    ok("ApplyLineageChanges", {"lineage_id": body["lineage_id"], "operations": [
        {"op": "update", "kind": "wire", "id": wire_id, "changes": {"config.invoke_profiles": profiles}}]})
    familize.sync_generated_structure(body["lineage_id"])
    current, current_block = family_tasks._guide_family(_find_resident(block["family"]["steward"]))
    guide = family_tasks.configured(current, current_block)["recovery"]["guide"]
    assert guide == (original if custom else family_tasks.TASKS["recovery"][3])
    assert next(w for w in current["program"]["wires"] if w["id"] == wire_id)["config"]["invoke_profiles"]["effect"]["arguments"]["family_tasks"]["value"]["recovery"]["guide"] == guide


def test_first_turn_has_guide_and_later_turns_only_have_a_readable_reference(configured_family):
    _, block = configured_family
    rid = block["family"]["router"]
    first = ok("GetPromptInjectionPreview", {"resident_id": rid, "turn": "first"})
    later = ok("GetPromptInjectionPreview", {"resident_id": rid, "turn": "later"})
    assert any(p["id"] == "family_work_guide" and p["sent"] for p in first["parts"])
    assert not any(p["id"] == "family_work_guide" and p["sent"] for p in later["parts"])


def test_roster_sync_deletes_generated_quota_watch_and_keeps_task_templates(configured_family):
    """旧实例的额度源、Watch 和 Route 一起删除，既有任务配置保留。"""
    body, block = configured_family
    catalog = lineage_aggregate.lineage_catalog_store()
    body = catalog.get(body["lineage_id"])
    block = next(b for b in body["function_blocks"] if b["id"] == block["id"])
    before = family_tasks.configured(body, block)
    legacy = "event_source_legacyquota"
    body["program"]["components"].append({"id": legacy, "kind": "event_source", "config": {"event_type": "resident.account_quota_low"}})
    block["elements"].append({"id": legacy, "kind": "component", "key": "role_account_quota"})
    availability = next(e["id"] for e in block["elements"] if e["key"] == "role_availability")
    for key, kind, target in [("watch_role_account_quota:" + block["family"]["router"], "watch", block["family"]["router"]),
                              ("check_role_quota", "route", availability)]:
        wid = "wire_legacy" + kind
        wire = copy.deepcopy(next(w for w in body["program"]["wires"] if w["kind"] == kind))
        wire.update(id=wid, source=legacy, target=target)
        body["program"]["wires"].append(wire)
        block["elements"].append({"id": wid, "kind": "wire", "key": key})
    # Persist the old graph, then exercise the actual startup migration and
    # commit path (including validation and obsolete runtime cleanup).
    catalog.upsert(body)
    assert familize.sync_generated_structure(body["lineage_id"])["status"] == "synced"
    body = graph(body["lineage_id"])
    block = next(b for b in body["function_blocks"] if b["id"] == block["id"])
    assert not any(c["id"] == legacy for c in body["program"]["components"])
    assert not any(w["source"] == legacy for w in body["program"]["wires"])
    assert not any("role_account_quota" in e["key"] or e["key"] == "check_role_quota" for e in block["elements"])
    assert family_tasks.configured(body, block) == before
    assert familize.sync_generated_structure(body["lineage_id"])["status"] == "unchanged"


def test_account_policy_tracks_live_binding_for_any_resident(configured_family, monkeypatch):
    """准入使用任意 Resident 的实际 Session 账号，不依赖 Family 角色。"""
    from management_portal.society_service import resident_account_policy, resident_backend
    from tests.cases.test_family_quota import _account
    _, block = configured_family
    binding = {"backend_route_id": "one"}
    monkeypatch.setattr(resident_backend, "session_record", lambda record: binding)
    monkeypatch.setattr(resident_backend, "execution_provider", lambda record: "codex")
    accounts = [_account("one", 9), _account("two", 80)]
    for rid in [block["family"]["router"], *block["family"]["members"]]:
        record = _find_resident(rid)
        binding["backend_route_id"] = "one"
        assert resident_account_policy.resident_account(record, accounts)["account_id"] == "codex_one"
        binding["backend_route_id"] = "two"
        assert resident_account_policy.resident_account(record, accounts)["account_id"] == "codex_two"


def test_sync_deletes_automatic_progress_and_steward_summary_watch(legacy_family):
    body, block = legacy_family
    catalog = lineage_aggregate.lineage_catalog_store()
    body = catalog.get(body["lineage_id"])
    block = next(b for b in body["function_blocks"] if b["id"] == block["id"])
    ids = {e["key"]: e["id"] for e in block["elements"]}
    program = body["program"]
    for key, kind, source, target in [
        ("request_progress", "route", ids["facade_inbox"], "effect_oldprogress"),
        ("watch_member_done:" + block["family"]["steward"], "watch", ids["member_done"], block["family"]["steward"]),
    ]:
        wire = copy.deepcopy(next(w for w in program["wires"] if w["kind"] == kind))
        wire.update(id="wire_oldsummary" + kind, source=source, target=target)
        program["wires"].append(wire)
        block["elements"].append({"id": wire["id"], "kind": "wire", "key": key})
    effect = copy.deepcopy(next(c for c in program["components"] if c["id"] == ids["summary_rollup"]))
    effect["id"] = "effect_oldprogress"
    program["components"].append(effect)
    block["elements"].append({"id": effect["id"], "kind": "component", "key": "progress_report"})
    route = next(w for w in program["wires"] if w["id"] == ids["request_summary"])
    route["config"]["invoke_profiles"]["effect"]["arguments"]["family_tasks"]["value"]["summary"]["guide"] = "保留用户定制摘要指南"
    before = copy.deepcopy(route)
    catalog.upsert(body)
    assert familize.sync_generated_structure(body["lineage_id"])["status"] == "synced"
    body = graph(body["lineage_id"])
    block = next(b for b in body["function_blocks"] if b["id"] == block["id"])
    assert not {"progress_report", "request_progress", "watch_member_done:" + block["family"]["steward"]} & {e["key"] for e in block["elements"]}
    assert next(w for w in body["program"]["wires"] if w["id"] == before["id"])["config"] == before["config"]
    watched = {w["target"] for w in body["program"]["wires"] if w["kind"] == "watch" and w["source"] == ids["member_done"]}
    assert watched == set(block["family"]["members"])
    assert "progress" not in family_tasks.configured(body, block)
    steward = _find_resident(block["family"]["steward"])
    assert "Steward 不维护自身工作摘要" in family_tasks.guide(steward)[2]
    # Historical batch context remains readable after removal of its old ISA.
    prompt = family_tasks.render(steward, "progress", {"batch_id": "old_batch"})
    assert 'old_batch' in prompt and 'GetFacadeSummaryInputs' in prompt
    assert 'PublishFamilyProgress' not in prompt
    assert familize.sync_generated_structure(body["lineage_id"])["status"] == "unchanged"


@pytest.mark.parametrize("trigger", ["queue", "review", "summary"])
@pytest.mark.parametrize("custom", [False, True])
def test_unified_summary_default_migration_preserves_custom_guides(trigger, custom):
    old = getattr(family_tasks, "_PRE_UNIFIED_" + trigger.upper() + "_GUIDE")
    saved = {"guide": "自定义" if custom else old, "prompt": "自定义任务 ${facts}"}
    result = family_tasks.saved_fields(trigger, saved)
    assert (result.get("guide") == "自定义") if custom else ("guide" not in result)
    assert result["prompt"] == saved["prompt"]
    if trigger == "summary":
        assert "prompt" not in family_tasks.saved_fields(trigger, {"prompt": family_tasks._PRE_UNIFIED_SUMMARY_PROMPT})


def test_quota_guide_preserves_context_and_migrates_only_shipped_defaults(configured_family):
    _, block = configured_family
    for old in (family_tasks._PRE_SUBSCRIPTION_QUOTA_GUIDE, family_tasks._PRE_PRESERVE_QUOTA_GUIDE,
                "用 CheckRelayTarget 核对原选成员的接单状态。接单开放时用 RelayMessage 转交原请求。成员关闭接单时保留原请求，按职责寻找已开放接单的成员。"):
        assert family_tasks.saved_fields('quota', {'guide': old}) == {}
    custom = {'guide': '保留人工额度处理指南', 'prompt': '人工任务 ${facts}'}
    assert family_tasks.saved_fields('quota', custom) == custom
    steward = _find_resident(block['family']['steward'])
    guide = family_tasks.configured(*family_tasks._guide_family(steward))['quota']['guide']
    assert 'CheckRelayTarget' in guide and 'RelayMessage' in guide
    assert '是否撤回' in guide and '已有副本只核验回执' in guide
    assert '成员关闭接单时保留原请求' in guide
    assert 'RestartSession' not in guide and 'context_strategy=compact' not in guide
    prompt = family_tasks.render(steward, 'quota', {})
    path, version, rendered = family_tasks.guide(steward)
    assert path in prompt and version in prompt
    assert guide in rendered

def test_mute_limits_router_facts_and_solo_skips_model(configured_family, monkeypatch):
    from management_portal.society_service import family_chat_preferences as p, family_quota, family_task_dispatches
    _, block = configured_family
    f = block['family']; facade = _find_resident(f['facade']); a, b = f['members']
    deliveries = []
    monkeypatch.setattr(family_task_dispatches, 'deliver', lambda facade, target, trigger, facts, actor, **kw: deliveries.append(facts) or {'message_id':'sent'})
    def message(mid):
        msg = resident_input_queue_domain.build_message('user', 'test', ACTOR, message_id=mid)
        resident_conversation_stream.get_repository().accept_user_message(f['facade'], msg)
        return msg
    p.change(f['facade'], ACTOR, a, 'mute', True)
    assert p.allowed(facade, p.read(facade, ACTOR)) == [b]
    mid = 'msg_0000000000000221'; message(mid)
    family_task_dispatches.dispatch(f['facade'], 'route', f['facade'], source_message_id=mid)
    assert deliveries[0]['routing']['members'] == [b]
    p.change(f['facade'], ACTOR, b, 'solo', True)
    mid2 = 'msg_0000000000000222'; message(mid2)
    relays = []
    monkeypatch.setattr(family_quota, 'relay_message', lambda *args: relays.append(args) or {'status':'relayed', 'message_id':'original-copy'})
    result = family_task_dispatches.dispatch(f['facade'], 'route', f['facade'], source_message_id=mid2)
    assert result['status'] == 'relayed' and relays[0][2] == b
    assert len(deliveries) == 1
    p.change(f['facade'], ACTOR, b, 'mute', True)
    assert p.read(facade, ACTOR)['solo_member_id'] == b
    p.change(f['facade'], ACTOR, b, 'solo', False)
    mid3 = 'msg_0000000000000223'; message(mid3)
    with pytest.raises(ValueError, match='所有成员已 Mute'):
        family_task_dispatches.dispatch(f['facade'], 'route', f['facade'], source_message_id=mid3)
