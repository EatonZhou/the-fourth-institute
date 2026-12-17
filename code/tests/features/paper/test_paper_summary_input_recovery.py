"""
:module: workflow.paper
"""
from management_portal.features.paper import metadata
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from management_portal.features.paper import store as paper_store, summaries as summaries, projection as projection; from management_common.tasks import business_tasks
from management_portal.society_service.resident.handoff import ResidentInputTerminated

PAPER = 'paper_0123456789ab'
JOB = 'summary-original'
ACTOR = 'caller'
RECEIPT = projection.input_receipt({
    'schema': projection.PAPER_INPUT_RECEIPT_SCHEMA,
    'resident_id': 'summary-role', 'lineage_id': 'paper-lineage',
    'input_message_id': 'input-original', 'requested_message_id': 'planned-original',
    'event_id': 'event-original', 'reply_message_ids': ['reply-original'],
    'usage_message_id': 'reply-original',
})
ASSIGNED = {**RECEIPT, 'input_message_id': '', 'reply_message_ids': [], 'usage_message_id': ''}
RESULT = {'message': '这篇论文讨论机器人安全隔离及其适用边界。', 'usage': {'model_requests': 1}, 'invocation': RECEIPT}


@pytest.fixture
def env(tmp_path, monkeypatch):
    def authorize(paper_id, *, actor):
        if (paper_id, actor) != (PAPER, ACTOR):
            raise PermissionError("unreadable Paper")
    monkeypatch.setattr(summaries.paper_summary_input.permission_system, "permitted_ids",
                        lambda actor, instruction, field, ids: {PAPER}
                        if (actor, instruction, field, ids) == (ACTOR, "ReadResource", "address", [PAPER]) else set())
    monkeypatch.setattr(summaries.paper_summary_input, 'get_resource_service', lambda: Mock(get=authorize))
    bundle = tmp_path / 'bundle'
    bundle.mkdir()
    monkeypatch.setattr(paper_store.PAPER_STORE, 'manifest_for_paper_id', lambda _: (bundle / 'manifest.json', {}))
    monkeypatch.setattr(paper_store.PAPER_STORE, 'paper_dir_from_manifest', lambda *_: bundle)
    monkeypatch.setattr(paper_store, '_notify_paper_projection', lambda *_a, **_kw: None)
    monkeypatch.setattr(summaries, 'PAPER_STORE_ROOT', tmp_path)
    monkeypatch.setattr(summaries, '_paper_by_id', lambda _: {'id': PAPER, 'title': 'Example', 'abstract': 'Evidence with limitations'})
    monkeypatch.setattr(summaries, '_paper_store_file', lambda *_: bundle / 'summary.md')
    summaries._start_summary_task(PAPER, actor=ACTOR, job_id=JOB)
    sent = Mock(side_effect=lambda **options: send_result(options))
    monkeypatch.setattr(projection, 'turn', sent)
    monkeypatch.setattr(projection, 'resume', Mock(side_effect=lambda **options: send_result(options)))
    return sent, bundle


def send_result(options):
    from management_portal.society_service.workflow.paper_summary import current
    summary = current()
    assert (summary.actor, summary.paper_id, summary.job_id) == (ACTOR, PAPER, JOB)
    assert options['actor'] == summary.actor
    if 'resident_scope' in options:
        assert options['resident_scope'] == 'paper:summary'
    if options.get('on_assigned'):
        options['on_assigned'](deepcopy(ASSIGNED))
    if options.get('on_submitted'):
        options['on_submitted'](deepcopy(RECEIPT))
    return deepcopy(RESULT)


def read_job():
    return summaries._paper_run_record_by_job_id(PAPER, JOB)


def run():
    summaries._run_summary_job(PAPER, actor=ACTOR, job_id=JOB)


@pytest.mark.parametrize("label", [{}, {"schema": "different-format-label"}])
def test_new_job_persists_canonical_receipt_and_material_identity(env, label):
    sent, _ = env
    paper_store._update_paper_run_record(PAPER, {"job_id": JOB, "summary_input": {"phase": "new", **label}})
    run()
    job = read_job()
    assert job['summary_input']['receipt']['input_message_id'] == 'input-original'
    assert job['summary_input']['receipt']['resident_id'] == 'summary-role'
    assert job['summary_input']['receipt']['usage_message_id'] == 'reply-original'
    assert job['summary_input']['material_version']
    assert sent.call_args.kwargs['business_ref'] == JOB
    assert sent.call_args.kwargs['metadata']['material_attempt'] == JOB
    assert sent.call_count == 1 and job['status'] == 'done'


def test_legacy_running_never_delivers(env):
    sent, _ = env
    job = read_job()
    job.pop('summary_input', None)
    job['status'] = 'running'
    summaries._write_paper_run_record(PAPER, job)
    job = read_job()
    with pytest.raises(projection.InputConfirmationPending, match='no verified input locator'):
        run()
    assert read_job() == job
    sent.assert_not_called()


@pytest.mark.parametrize('status', ['queued', 'error'])
def test_legacy_without_locator_preserves_other_states(env, status):
    sent, _ = env
    job = read_job()
    job.pop('summary_input')
    job['status'] = status
    summaries._write_paper_run_record(PAPER, job)
    job = read_job()
    with pytest.raises(projection.InputConfirmationPending):
        run()
    assert read_job() == job
    sent.assert_not_called()


def test_assignment_timeout_confirms_then_resumes_original(env, monkeypatch):
    sent, _ = env
    def interrupted(**options):
        options['on_assigned'](ASSIGNED)
        raise TimeoutError('observation unavailable')
    sent.side_effect = interrupted
    with pytest.raises(TimeoutError):
        run()
    assert read_job()['status'] == 'queued'
    assert read_job()['summary_input']['recheck_at'] < read_job()['summary_input']['confirmation_deadline']
    due = read_job()['summary_input']['recheck_at']
    monkeypatch.setattr(summaries, '_now', lambda: due)
    confirm = Mock(return_value=RECEIPT)
    monkeypatch.setattr(projection, 'confirm_input', confirm)
    # Recovery is independent of changed/absent current paper material.
    monkeypatch.setattr(summaries, '_paper_by_id', lambda _: {'id': PAPER})
    run()
    assert confirm.call_args.kwargs['actor'] == ACTOR
    assert confirm.call_args.kwargs['receipt']['input_message_id'] == ''
    args = projection.resume.call_args.kwargs
    assert args['message_id'] == 'input-original' and args['resident_id'] == 'summary-role'
    assert args['actor'] == ACTOR
    assert 'prompt' not in args
    assert sent.call_count == 1 and read_job()['status'] == 'done'


def test_lost_pre_receipt_reply_never_replays(env):
    sent, _ = env
    sent.side_effect = TimeoutError('no receipt observed')
    with pytest.raises(TimeoutError):
        run()
    with pytest.raises(projection.InputConfirmationPending):
        run()
    assert sent.call_count == 1 and read_job()['status'] == 'queued'
    projection.resume.assert_not_called()


def test_intent_write_failure_prevents_dispatch(env, monkeypatch):
    sent, _ = env
    original = paper_store._update_paper_run_record
    def fail_intent(paper_id, patch):
        if (patch.get('summary_input') or {}).get('phase') == 'dispatching':
            raise OSError('durable intent unavailable')
        original(paper_id, patch)
    monkeypatch.setattr(paper_store, '_update_paper_run_record', fail_intent)
    with pytest.raises(OSError):
        run()
    sent.assert_not_called()


def test_terminal_input_retains_receipt_and_observes_same_failure(env, monkeypatch):
    sent, _ = env
    error = ResidentInputTerminated({'state': 'failed', 'error': {'message': 'restricted profile rejected'}})
    def terminal(**options):
        options['on_submitted'](RECEIPT)
        raise error
    sent.side_effect = terminal
    with pytest.raises(ResidentInputTerminated):
        run()
    assert read_job()['status'] == 'error'
    assert read_job()['summary_input']['receipt']['input_message_id'] == 'input-original'
    monkeypatch.setattr(projection, 'confirm_input', Mock(return_value=RECEIPT))
    projection.resume.side_effect = error
    with pytest.raises(ResidentInputTerminated):
        run()
    assert sent.call_count == 1
    assert projection.resume.call_args.kwargs['message_id'] == 'input-original'


def test_result_save_failure_uses_cached_output_and_repairs_usage(env, monkeypatch):
    sent, bundle = env
    original = metadata.write
    monkeypatch.setattr(metadata, 'write', Mock(side_effect=OSError('disk unavailable')))
    with pytest.raises(OSError):
        run()
    assert read_job()['summary_input']['phase'] == 'generated'
    assert read_job()['status'] == 'queued'
    assert (bundle / 'summary.md').is_file()
    monkeypatch.setattr(metadata, 'write', original)
    run()
    assert metadata.read('usage', bundle / 'summary.md')
    assert sent.call_count == 1 and read_job()['status'] == 'done'
    projection.resume.assert_not_called()


def test_parallel_same_job_dispatches_once(env):
    sent, _ = env
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: run(), range(2)))
    assert sent.call_count == 1 and read_job()['status'] == 'done'


def test_wrong_caller_rejected_without_receipt_or_job_mutation(env):
    sent, _ = env
    before = read_job()
    with pytest.raises(PermissionError):
        summaries._run_summary_job(PAPER, actor='other', job_id=JOB)
    assert read_job() == before
    sent.assert_not_called()


def test_changed_canonical_identity_rejected(env):
    sent, _ = env
    def changed(**options):
        options['on_submitted'](RECEIPT)
        options['on_submitted']({**RECEIPT, 'input_message_id': 'wrong-input'})
    sent.side_effect = changed
    with pytest.raises(projection.PaperInputIdentityError):
        run()
    assert read_job()['summary_input']['receipt']['input_message_id'] == 'input-original'
    assert read_job()['status'] == 'queued'


def test_assignment_after_receipt_cannot_erase_identity(env):
    sent, _ = env
    def reordered(**options):
        options['on_submitted'](RECEIPT)
        options['on_assigned'](ASSIGNED)
        return deepcopy(RESULT)
    sent.side_effect = reordered
    run()
    assert read_job()['summary_input']['receipt']['input_message_id'] == 'input-original'


def test_repeated_create_cannot_reset_accepted_intent(env):
    sent, _ = env
    run()
    before = read_job()
    summaries._start_summary_task(PAPER, actor=ACTOR, job_id=JOB)
    assert not summaries._create_summary_job(PAPER, actor=ACTOR, job_id=JOB)
    assert read_job() == before
    assert sent.call_count == 1


def test_other_saved_summary_does_not_skip_original_input_confirmation(env, monkeypatch):
    sent, bundle = env
    def interrupted(**options):
        options['on_submitted'](RECEIPT)
        raise TimeoutError('original input still unobserved')
    sent.side_effect = interrupted
    with pytest.raises(TimeoutError):
        run()
    (bundle / 'summary.md').write_text('A different job saved this result.')
    monkeypatch.setattr(projection, 'confirm_input', Mock(return_value=RECEIPT))
    projection.resume.side_effect = ResidentInputTerminated({'state': 'failed'})
    with pytest.raises(ResidentInputTerminated):
        run()
    assert projection.resume.call_args.kwargs['message_id'] == 'input-original'
    assert read_job()['status'] == 'error' and sent.call_count == 1
    assert (bundle / 'summary.md').read_text() == 'A different job saved this result.'


def test_delayed_error_callback_cannot_downgrade_done(env):
    run()
    before = read_job()
    summaries.expire_task(JOB, {'paper_id': PAPER, 'actor': ACTOR}, 'older observation')
    assert read_job() == before


def test_background_confirmation_expires_once_without_redelivery(env, monkeypatch):
    sent, _ = env
    clock = [100.0]
    sleeps = []
    def wait(delay):
        sleeps.append(delay)
        clock[0] += delay
    monkeypatch.setattr(summaries, "_now", lambda: clock[0])
    monkeypatch.setattr(summaries.paper_summary_input, "_now", lambda: clock[0])
    monkeypatch.setattr(summaries.time, "sleep", wait)
    monkeypatch.setattr(summaries.paper_summary_input, "CONFIRMATION_SECONDS", 24)
    sent.side_effect = TimeoutError("No receipt")
    while delay := summaries.run_task(JOB, {"paper_id": PAPER, "actor": ACTOR}):
        assert delay.reason == "Waiting for original summary input confirmation"
        wait(delay.delay)
    assert sleeps == [5, 10, 9]
    assert read_job()["status"] == "error"
    assert "timed out" in read_job()["error"]
    run()
    assert sent.call_count == 1


def test_changed_binding_ends_new_submission_with_original_reason(env, monkeypatch):
    from management_portal.society_service.workflow import paper_summary
    from management_portal.workbench import native

    sent, _ = env
    sent.side_effect = lambda **options: native.turn("paper", workflow={"name": "paper:summary"}, **options)
    monkeypatch.setattr(paper_summary.Summary, "workflow", Mock(side_effect=PermissionError("Paper summary workflow has changed")))
    with pytest.raises(paper_summary.SummarySubmissionDenied):
        run()
    job = read_job()
    assert job["status"] == "error"
    assert job["error"] == "Paper summary workflow has changed"
    assert job["summary_input"]["receipt"]["submission_state"] == "not_submitted"
    assert summaries.run_task(JOB, {"paper_id": PAPER, "actor": ACTOR}) is None
    assert sent.call_count == 1


def test_explicit_summary_rejection_retains_locator_and_reason(env):
    from management_portal.society_service.workflow.lineage_workflows import WorkflowFailed
    sent, _ = env
    sent.side_effect = WorkflowFailed({"resident_id": "summary-role", "lineage_id": "paper-lineage"},
                                      {"instruction_id": "inst-example", "submission_reason": "binding rejected"})
    with pytest.raises(WorkflowFailed):
        run()
    job = read_job()
    assert job["status"] == "error" and job["error"] == "binding rejected"
    assert job["summary_input"]["receipt"]["submission_reason"] == "binding rejected"
    assert job["summary_input"]["receipt"]["instruction_id"] == "inst-example"
    run()
    assert sent.call_count == 1


@pytest.mark.parametrize("phase", ["new", "dispatching", "generated"])
def test_revoked_paper_access_stops_submission_and_recovery(env, monkeypatch, phase):
    from management_portal.features.paper import summary_input
    sent, _ = env
    permission = Mock(return_value=set())
    monkeypatch.setattr(summary_input.permission_system, "permitted_ids", permission)
    paper_store._update_paper_run_record(PAPER, {"job_id": JOB, "summary_input": {
        "phase": phase, "receipt": RECEIPT}})
    with pytest.raises(PermissionError, match="Paper read permission"):
        run()
    permission.assert_called_once_with(ACTOR, "ReadResource", "address", [PAPER])
    sent.assert_not_called()
    projection.resume.assert_not_called()


@pytest.mark.parametrize("actor", ["reader", "resident_000000001234"])
def test_fixed_summary_rpc_and_recovery_keep_the_original_reader(actor, monkeypatch):
    from management_portal.hatg import isa_client
    from management_portal.hatg.contracts import InstructionContext
    from management_portal.society_service.resident import handoff
    from management_portal.society_service.workflow.paper_summary import Summary

    binding = dict(resident_id="resident_000000000011", lineage_id="lineage_000000000010",
                   event_source_id="event-source", effect_id="effect-summary")
    leader = "resident_000000000012"
    input_id = "msg_" + "1" * 32
    reply_id = "msg_" + "2" * 32
    def authorize(resource, *, actor):
        assert resource == PAPER and actor == reader

    reader = actor
    monkeypatch.setattr(summaries.paper_summary_input.permission_system, "permitted_ids",
                        lambda principal, instruction, field, ids: {PAPER}
                        if (principal, instruction, field, ids) == (reader, "ReadResource", "address", [PAPER]) else set())
    monkeypatch.setattr(summaries.paper_summary_input, "get_resource_service", lambda: Mock(get=authorize))
    monkeypatch.setattr(Summary, "target", lambda self: {k: binding[k] for k in ("resident_id", "lineage_id")})
    monkeypatch.setattr(Summary, "workflow", lambda self: (binding, leader))
    monkeypatch.setattr(handoff, "ensure_notification_listener", lambda: None)
    triggers = []
    def trigger(payload, context):
        received = InstructionContext.from_payload(context.to_payload())
        assert received.caller == leader
        assert received.paper_summary_request == (PAPER, JOB, reader)
        assert payload["instruction"] == "TriggerEvent"
        assert payload["arguments"]["event_source_id"] == binding["event_source_id"]
        triggers.append(payload["idempotency_key"])
        return {"event_id": "event-summary", "delivery": {"results": [
            {"target_id": binding["effect_id"], "status": "executed",
             "typed_outputs": {"resident_id": binding["resident_id"], "message_id": input_id}}]}}
    monkeypatch.setattr(isa_client.routing, "execute_or_raise", trigger)
    observed = []
    def observe(**handle):
        assert handle == {"actor": leader, "lineage_id": binding["lineage_id"],
                          "resident_id": binding["resident_id"], "message_id": input_id}
        observed.append(handle)
        if len(observed) == 1:
            raise TimeoutError("worker interrupted")
        return {"result": {**binding, "message_id": input_id, "status": "completed",
                "message": "summary text", "usage": {}, "messages": [
                    {"role": "agent", "message_id": reply_id, "reply_to_message_id": input_id}]}}
    monkeypatch.setattr(handoff, "observe_invocation", observe)
    summaries._start_summary_task(PAPER, actor=actor, job_id=JOB)
    arguments = dict(paper_id=PAPER, job_id=JOB, actor=actor, prompt="paper text", metadata={"paper_id": PAPER})
    with pytest.raises(TimeoutError, match="interrupted"):
        summaries.paper_summary_input.reply(**arguments)
    content, usage = summaries.paper_summary_input.reply(**arguments)
    assert content == "summary text" and usage["invocation"]["input_message_id"] == input_id
    assert read_job()["actor"] == actor and len(triggers) == 1 and len(observed) == 2
