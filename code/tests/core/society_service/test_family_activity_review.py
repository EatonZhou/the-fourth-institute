"""Business completion records gate periodic review without idle model work.

:module: lineage.family
:design: decision_89b9df038a95, decision_a64b3ea2c3c5, decision_b77fde81e7a0
"""

from tests.support.family_tasks_test_support import configured_family  # noqa: F401 - fixture dependencies
from tests.support.family_activity_review_test_support import team
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from types import SimpleNamespace

import pytest

from management_portal.society_service.family import review as family_review
from management_portal.society_service.state_store import get_lineage_data_store
from management_portal.society_service.templates import familize
from management_portal.society_service.lineage.program_effect_execution import _family_note_context
from management_portal.hatg.contracts import InstructionContext
from tests.support.isa_test_support import ACTOR, run
from tests.support.family_tasks_test_support import charters, future_creation_store, lineage




def test_idle_family_records_only_then_busy_defers_and_many_completions_coalesce(team, monkeypatch):
    t = team
    t.before = lambda name, args: pytest.fail('unchanged activity must not read runtime') if name == 'ListResidentStates' else None
    assert t.check()['status'] == 'unchanged'
    t.before = lambda *a: None
    assert t.check()["status"] == "unchanged"
    first, second = t.completed(1), t.completed(2)
    for event in [second, first, second]:
        assert t.check(event)["status"] == "recorded"
    t.runtime["work_state"] = "running"
    assert t.check()["status"] == "busy"
    t.runtime["work_state"] = "idle"
    sent = t.check()
    assert sent["status"] == "requested"
    message = t.repo.message(t.family["steward"], sent["message_id"])
    assert message["author_id"] == t.family["facade"]
    assert t.repo.input_state(t.family["steward"], sent["message_id"])["state"] == "queued"
    assert t.check(first)["status"] == "recorded"
    assert t.check()["status"] == "unchanged"
    ledger = t.ledger()
    assert ledger["activity"] == ledger["reviewed"]
    assert ledger["activity"][t.family["members"][0]][1] == second["payload"]["message_id"]


def test_crash_after_acceptance_reuses_intent_and_keeps_work_arriving_during_dispatch(team, monkeypatch):
    t = team
    t.check(t.completed(1))
    second = t.completed(2)
    accepted = []
    def after(name, args, value):
        if name == 'DeliverMessage':
            accepted.append(value['message_id'])
            t.after = lambda *a: None
            t.check(second)
            raise OSError('after admission')
    t.after = after
    with pytest.raises(OSError, match='after admission'):
        t.check()
    mid = accepted[0]
    original = deepcopy(t.repo.message(t.family['steward'], mid))
    assert t.ledger()['pending']['message_id'] == mid
    t.repo.commit_user_message(t.family['steward'], original)
    original = deepcopy(t.repo.message(t.family['steward'], mid))
    t.repo.set_input_state(t.family['steward'], mid, 'cancelled')
    t.runtime['work_state'] = 'running'
    assert t.check()['message_id'] == mid
    assert t.repo.message(t.family['steward'], mid) == original
    assert t.repo.input_state(t.family['steward'], mid)['state'] == 'cancelled'
    assert t.check()['status'] == 'busy'
    t.runtime['work_state'] = 'idle'
    assert t.check()['message_id'] != mid
    assert t.check()['status'] == 'unchanged'


def test_concurrent_timer_checks_admit_one_review(team):
    t = team
    t.check(t.completed(1))
    def check(_):
        return t.check()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(check, range(2)))
    assert all(x['status'] in {'requested', 'unchanged', 'busy'} for x in results)
    mids = {x['message_id'] for x in results if x.get('message_id')}
    assert len(mids) == 1
    assert [r['message_id'] for r in t.repo.input_states(t.family['steward']) if r['message_id'] in mids] == list(mids)
    assert t.ledger()['activity'] == t.ledger()['reviewed']


def test_clock_rollback_and_repeated_terminal_updates_use_first_completion_order(team):
    t = team
    first = t.completed(1)
    assert t.check(first)["status"] == "recorded"
    first_review = t.check()["message_id"]
    second = t.completed(2)
    member = second["subject_resident_id"]
    # Later durable completion, but a lower wall clock than the first input.
    t.repo.set_input_state(member, second["payload"]["message_id"], "completed", updated_at="2026-10-01T00:00:00Z")
    assert t.check(second)["status"] == "recorded"
    assert t.check()["message_id"] != first_review
    t.repo.set_input_state(member, first["payload"]["message_id"], "completed", updated_at="2027-01-01T00:00:00Z")
    assert t.check(first)["status"] == "recorded"
    assert t.check()["status"] == "unchanged"


@pytest.mark.parametrize("column_type", ["text", "jsonb"])
def test_completed_cursor_reads_installed_text_and_new_jsonb_columns(team, column_type):
    t = team
    event = t.completed(1)
    member, mid = event["subject_resident_id"], event["payload"]["message_id"]
    database = get_lineage_data_store().database
    with database.read() as c:
        original = c.execute("SELECT data_type FROM information_schema.columns WHERE "
                             "table_schema=current_schema() AND table_name='conversation_events' "
                             "AND column_name='payload_json'").fetchone()["data_type"]
    assert original in {"text", "jsonb"}
    expected = t.repo.completed_input_cursor(member, mid)
    try:
        database.write(lambda c: c.execute("ALTER TABLE conversation_events ALTER COLUMN payload_json "
                                           f"TYPE {column_type} USING payload_json::{column_type}"))
        assert t.repo.completed_input_cursor(member, mid) == expected
        assert t.check(event)["status"] == "recorded"
        assert t.check()["status"] == "requested"
        assert t.check()["status"] == "unchanged"
    finally:
        database.write(lambda c: c.execute("ALTER TABLE conversation_events ALTER COLUMN payload_json "
                                           f"TYPE {original} USING payload_json::{original}"))


def test_legacy_timestamp_pending_keeps_facts_and_migrates_only_recorded_positions(team, monkeypatch):
    t = team
    event = t.completed(1)
    t.check(event)
    def stop(name, args, value):
        if name == 'DeliverMessage':
            raise OSError('after admission')
    t.after = stop
    with pytest.raises(OSError):
        t.check()
    value = t.ledger()
    mid = value['pending']['message_id']
    # Historical owner records always carried both watermarks; new SharedState
    # lazily creates reviewed only after its first successful checkpoint.
    value.setdefault('reviewed', {})
    value['activity'][event['subject_resident_id']] = [1793491201.0, event['payload']['message_id']]
    value['pending']['activity'] = deepcopy(value['activity'])
    frozen = deepcopy(value['pending'])
    migrated = family_review.migrate_activity_review(value, t.repo.completed_input_cursor)
    assert migrated['pending'] == frozen
    assert migrated['activity'][event['subject_resident_id']][0] == t.repo.completed_input_cursor(event['subject_resident_id'], event['payload']['message_id'])
    t.write(migrated)
    original = deepcopy(t.repo.message(t.family['steward'], mid))
    t.after = lambda *a: None
    assert t.check()['message_id'] == mid
    assert t.repo.message(t.family['steward'], mid) == original
    assert t.ledger()['activity'] == t.ledger()['reviewed']
    assert t.check()['status'] == 'unchanged'


def test_accepted_review_consumes_snapshot_after_steward_change_without_readmission(team, monkeypatch):
    t = team
    t.check(t.completed(1))
    def stop(name, args, value):
        if name == 'DeliverMessage':
            raise OSError('after admission')
    t.after = stop
    with pytest.raises(OSError):
        t.check()
    frozen = deepcopy(t.ledger()['pending'])
    mid, old = frozen['message_id'], t.family['steward']
    t.repo.commit_user_message(old, t.repo.message(old, mid))
    t.repo.set_input_state(old, mid, 'cancelled')
    before = deepcopy(t.repo.message(old, mid))
    replacement = t.family['members'][0]
    t.target(replacement)
    t.after = lambda *a: None
    t.calls.clear()
    # The current Effect holds a mismatched frozen target for explicit resolution.
    # It never consumes or redirects that intent under the replacement binding.
    assert t.check()['status'] == 'target_changed'
    assert t.ledger()['pending'] == frozen
    assert not any(n == 'DeliverMessage' for n,a in t.calls)
    assert t.repo.input_state(old, mid)['state'] == 'cancelled'
    assert t.repo.message(old, mid) == before
    assert t.repo.message(replacement, mid) is None


def test_steward_change_between_snapshot_and_dispatch_does_not_admit_wrong_target(team, monkeypatch):
    t = team
    t.check(t.completed(1))
    def stop(name, args):
        if name == 'DeliverMessage':
            raise OSError('before admission')
    t.before = stop
    with pytest.raises(OSError):
        t.check()
    pending = deepcopy(t.ledger()['pending'])
    replacement = t.family['members'][0]
    t.target(replacement)
    t.before = lambda *a: None
    assert t.check()['status'] == 'target_changed'
    assert t.ledger()['pending'] == pending and not t.ledger().get('reviewed')
    assert t.repo.message(t.family['steward'], pending['message_id']) is None
    assert t.repo.message(replacement, pending['message_id']) is None


def test_member_departure_keeps_recorded_work_but_rejects_new_records(team, monkeypatch):
    t = team
    first = t.completed(1)
    t.check(first)
    later = t.completed(2)
    run('UpdateFamily', {'lineage_id': t.body['lineage_id'], 'family_id': t.block['id'],
        'remove_member_ids': [first['subject_resident_id']]}, actor=ACTOR).raise_for_error()
    assert t.check(later)['status'] == 'skipped'
    assert t.check()['status'] == 'requested'
    ledger = t.ledger()
    assert ledger['activity'] == ledger['reviewed']
    assert ledger['reviewed'][first['subject_resident_id']][1] == first['payload']['message_id']
    assert t.check()['status'] == 'unchanged'


def test_receipt_from_different_facts_cannot_consume_pending_activity(team, monkeypatch):
    t = team
    t.check(t.completed(1))
    def interrupted(name, args, value):
        if name == 'DeliverMessage':
            raise OSError('after admission')
    t.after = interrupted
    with pytest.raises(OSError, match='after admission'):
        t.check()
    value = t.ledger()
    pending = value['pending']
    pending['activity'][t.family['members'][0]][0] += 1
    t.write(value)
    t.after = lambda *a: None
    with pytest.raises(Exception):
        t.check()
    assert t.ledger()['pending'] and not t.ledger()['reviewed']


def test_failed_admission_preserves_intent_and_paused_family_does_not_consume(team, monkeypatch):
    t = team
    t.check(t.completed(1))
    attempts = []
    def fail(name, args):
        if name == 'DeliverMessage':
            attempts.append(args['message']['message_id'])
            raise OSError('before admission')
    t.before = fail
    with pytest.raises(OSError, match='before admission'):
        t.check()
    frozen = deepcopy(t.ledger()['pending'])
    t.before = lambda *a: None
    t.runtime['intake_state'] = 'closed'
    assert t.check()['status'] == 'paused'
    assert t.ledger()['pending'] == frozen
    t.runtime['intake_state'] = 'open'
    assert t.check()['message_id'] == attempts[0]
    assert t.check()['status'] == 'unchanged'


@pytest.mark.parametrize("state", [{}, {"work_state": "unknown", "queued_count": 0},
                                  {"work_state": "idle"}, {"work_state": "idle", "queued_count": 1}])
def test_unknown_or_queued_runtime_is_not_idle(monkeypatch, state):
    monkeypatch.setattr(family_review.resident_protocol, "read_resident_state_snapshots",
                        lambda _: {"steward": {"state": state}})
    assert not family_review._idle("steward")


@pytest.mark.parametrize("kind", ["failed", "maintenance", "info", "role", "unknown"])
def test_only_completed_business_members_record_activity(team, monkeypatch, kind):
    t = team
    event = t.completed(1, state="failed" if kind == "failed" else "completed")
    if kind == "maintenance":
        monkeypatch.setattr(t.repo, "message_business_ref", lambda *_: "duty/work-summary-reminder")
    if kind == "info":
        monkeypatch.setattr(family_review.resident_held_infos, "is_info", lambda *_: True)
    if kind == "role":
        event["subject_resident_id"] = t.family["steward"]
    if kind == "unknown":
        event["payload"]["message_id"] = "msg_" + "f" * 32
        from management_portal.hatg.contracts import InstructionError
        # The current read boundary rejects absent persisted receipts. It must
        # not manufacture activity or turn a missing input into completed work.
        with pytest.raises(InstructionError):
            t.check(event)
    else:
        assert t.check(event)["status"] == "skipped"
    assert not t.ledger().get('activity')
    assert t.check()["status"] == "unchanged"


def test_structure_upgrade_preserves_interval_custom_prompt_and_user_workflows(team):
    from management_portal.society_service.family import definition as family_definition, review_effects as family_review_effects, tasks as family_tasks
    t = team
    body = deepcopy(t.body)
    block = next(x for x in body["function_blocks"] if x["id"] == t.block["id"])
    # This test upgrades an installed pre-Role graph. Current Role duties own
    # their scripts, so roster reconciliation deliberately preserves their edits.
    old_elements = deepcopy(list(family_definition.family_elements(body, block)))
    nested = {e['id'] for e in old_elements if e['kind'] == 'function_block'}
    body['function_blocks'] = [b for b in body['function_blocks'] if b['id'] not in nested]
    block['elements'] = [e for e in old_elements if e['kind'] != 'function_block']
    block['family'].pop('role_bindings', None)
    ids = {x["key"]: x["id"] for x in block['elements']}
    timer = next(x for x in body["program"]["components"] if x["id"] == ids["periodic_review"])
    timer["config"]["interval_seconds"] = 12345
    route = next(x for x in body["program"]["wires"] if x["id"] == ids["notify_periodic_review"])
    route['config']['invoke_profiles']['effect']['arguments']['family_tasks'] = {
        'value': family_tasks.defaults('notify_periodic_review')}
    route["config"]["invoke_profiles"]["effect"]["arguments"]["family_tasks"]["value"]["review"]["prompt"] = "Custom ${facts}"
    workflow = {"id": "effect_ffffffffffff", "kind": "effect", "title": "User timer task", "config": {"script": "output ok=true", "endpoints": []}}
    body["program"]["components"].append(deepcopy(workflow))
    block["elements"].append({"id": workflow["id"], "kind": "component", "key": "workflow:" + workflow["id"]})
    # Simulate the old unconditional generated Effect while retaining its stable ID.
    old = next(x for x in body["program"]["components"] if x["id"] == ids["notify_periodic_review_task"])
    old["config"]["script"] = "DispatchFamilyTask resident_id=\"${arguments.facade}\" trigger=\"review\""
    familize.reconcile_in_body(body, block, ACTOR)
    current = next(x for x in body['program']['components'] if x['id'] == old['id'])
    assert current['config']['script'] == family_review_effects.NOTICE
    assert timer["config"]["interval_seconds"] == 12345
    assert route["config"]["invoke_profiles"]["effect"]["arguments"]["family_tasks"]["value"]["review"]["prompt"] == "Custom ${facts}"
    assert next(x for x in body["program"]["components"] if x["id"] == workflow["id"]) == workflow
    snapshot = deepcopy(body)
    familize.reconcile_in_body(body, block, ACTOR)
    assert body == snapshot


def test_generated_check_binds_own_family_but_not_external_or_other_components(team):
    from management_portal.society_service.family import definition as family_definition
    t = team
    f = t.family
    context = InstructionContext(caller="resident_eeeeeeeeeeee", entry="lineage")
    ids = {x["key"]: x["id"] for x in family_definition.family_elements(t.body, t.block)}
    args = {"lineage_id": t.body["lineage_id"], "key": f"family.{t.block['id']}.review"}
    event = SimpleNamespace(type="time.reached", payload={}, subject_resident_id="")
    def scoped(key, arguments=args, entry=context, instruction='GetSharedState'):
        return _family_note_context(t.body, ids[key], instruction, arguments, entry,
                                    lineage_id=t.body["lineage_id"], event=event)
    assert run("GetSharedState", args, actor=context.caller).error
    assert scoped("notify_periodic_review_task").caller == f["facade"]
    assert run("GetSharedState", args, actor=f["facade"], entry="lineage").raise_for_error()['value'] in (None, {})
    assert scoped("router").caller == context.caller
    assert scoped("notify_periodic_review_task", {**args, "key": "family.fbi_ffffffffffff.review"}).caller == context.caller
    assert scoped("notify_periodic_review_task", entry=InstructionContext(caller=context.caller, entry="web")).caller == context.caller
    recorded = t.completed(1)
    event.type, event.payload, event.subject_resident_id = recorded["type"], recorded["payload"], recorded["subject_resident_id"]
    read_args = {'resident_id': recorded['subject_resident_id'], 'message_id': recorded['payload']['message_id']}
    assert scoped('review_activity', read_args, instruction='GetInputState').caller == f['facade']
    for bad_args in [{**read_args, 'message_id': 'other'}, {**read_args, 'resident_id': f['facade']}]:
        assert scoped('review_activity', bad_args, instruction='GetInputState').caller == context.caller
    event.payload = {}
    assert scoped('review_activity', read_args, instruction='GetInputState').caller == context.caller
    assert t.check({**recorded, "payload": "bad"})["status"] == "skipped"
