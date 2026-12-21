"""Real temporary PostgreSQL, fake external transports; no deployed data/model.

:module: workflow.paper
"""
from tests.support.paper_translation_service_test_support import configure, ask, owner, request
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict
import threading
import time
import pytest
from management_portal.features.paper.job_records import tasks

from management_portal.execution.contracts import SystemInstructions
from management_portal.features.paper.reader_annotations import Conflict
from management_portal.features.paper.translation_google import GoogleTimeout, GoogleTransport
from management_portal.features.paper.translation_engines import MODEL, SYSTEM, RequestBudget












def test_google_success_and_actual_source_private_cache(owner):
    first = ask(owner)
    assert first['status'] == 'succeeded' and first['provider'] == 'google'
    assert first['google_request_ms'] == 12 and first['total_ms'] >= 0
    assert ask(owner, 'second')['cache'] == 'hit'
    assert ask(owner)['cache'] == 'hit'
    assert owner.catalog.by_name['google'].transport.calls == 1 and owner.execution.submits == 0
    ask(owner, 'other', actor='b')
    assert owner.catalog.by_name['google'].transport.calls == 2
    assert owner.get("b", first["task_id"])["task_id"] == first["task_id"]
    owner.revoked.add("b")
    with pytest.raises(PermissionError): owner.get('b', first['task_id'])
    # Operation/body conflicts are checked at the instruction entry point.


def test_resume_after_saved_timeout_before_first_model_plan(owner, monkeypatch):
    owner.catalog.by_name['google'].transport.fail = GoogleTimeout(3000)
    admitted = owner.cache.request("a", operation_id="recover", request=request())
    task = admitted["task_id"]
    def crash(*args):
        raise SystemExit("interrupted before planning")
    with monkeypatch.context() as patch:
        patch.setattr(owner, "_plan", crash)
        with pytest.raises(SystemExit, match="before planning"):
            owner._drive("a", task, allow_start=True)
    assert owner.catalog.by_name['google'].transport.calls == 1 and owner.execution.submits == 0
    original = owner.cache.descriptor('a', task)
    assert original['context'] == dict(document=request()['document'], google_timeout=3.0, deepseek_timeout=60.0)
    for name in ('deepseek', 'kimi'):
        configure(owner, name, budget=RequestBudget('deepseek_timeout', 22.0))
    result = owner._drive("a", task, allow_start=True)
    assert next(iter(owner.execution.requests.values())).runtime_options['timeout_seconds'] == 60
    assert owner.get('a', task)['google_request_ms'] == 3000
    assert result["provider"] == "deepseek" and result["google_request_ms"] == 3000
    assert owner.catalog.by_name['google'].transport.calls == owner.execution.submits == 1


def test_revoke_before_google_prevents_network_and_cache_hit_rechecks(owner):
    first = ask(owner)
    assert "text" not in owner.cache.get("a", first["task_id"])["outcome"]
    configure(owner, 'google', before=lambda: owner.revoked.add("a"))
    with pytest.raises(PermissionError):
        ask(owner, "replacement", refresh=True)
    with pytest.raises(PermissionError):
        ask(owner, "cached")
    assert owner.catalog.by_name['google'].transport.calls == 1 and owner.execution.submits == 0


def test_only_real_google_timeout_falls_back_and_preserves_source(owner):
    owner.catalog.by_name['google'].transport.fail = GoogleTimeout(3000)
    result = ask(owner)
    assert result['status'] == 'succeeded' and result['provider'] == 'deepseek'
    assert result['google_request_ms'] == 3000 and result['model'] == MODEL
    assert ask(owner, 'second')['cache'] == 'hit'
    assert owner.catalog.by_name['google'].transport.calls == 1 and owner.execution.submits == 1
    sent = next(iter(owner.execution.requests.values()))
    assert sent.provider == 'deepseek_primary' and sent.service_type == 'chat_completion'
    assert sent.runtime_options['parameters']['thinking'] == {'type':'disabled'}
    assert sent.runtime_options['timeout_seconds'] == 60 and sent.runtime_options['max_retries'] == 0
    assert sent.session.mode == 'stateless'


@pytest.mark.parametrize('mode,error,expected', [('auto', RuntimeError('HTTP 500'), 'google_failed'),
                                               ('google', GoogleTimeout(3000), 'google_timeout')])
def test_non_timeout_error_and_manual_timeout_never_fallback(owner, mode, error, expected):
    owner.catalog.by_name['google'].transport.fail = error
    value = ask(owner, mode=mode)
    assert value['status'] == 'failed' and value['error']['code'] == expected
    assert owner.execution.submits == 0
    assert ask(owner, 'retry', mode=mode)['cache'] == 'miss'


def test_manual_deepseek_has_no_google_request(owner):
    owner._plan('a', 'fixture-task', owner.prepare('a', request('deepseek')))
    value = ask(owner, mode='deepseek')
    assert value['provider'] == 'deepseek' and owner.catalog.by_name['google'].transport.calls == 0
    assert value['google_request_ms'] is None


def test_translation_final_protocol_payload_is_only_instruction_and_material(owner):
    """Capture the real Chat protocol's wire payload without network or billing."""
    from types import SimpleNamespace
    import json
    from management_portal.execution.contracts import ExecutionRequest
    from management_portal.execution.chat.completion_service import ChatCompletionService

    original_configuration = owner.catalog.by_name['deepseek'].configuration
    configure(owner, 'deepseek', configuration=lambda actor: {
        **original_configuration(actor), 'api_id': 'registered-translation-account'})
    payload = owner.prepare('a', request('deepseek'))
    configure(owner, 'deepseek', configuration=original_configuration)
    planned = ExecutionRequest.from_payload(owner._plan('a', 'wire-fixture', payload))
    calls = []
    class Registry:
        def get(self, key):
            return {'id': key, 'kind': 'openai_compatible_chat', 'default_model': MODEL}
        def request(self, key, endpoint, body, **kwargs):
            calls.append((key, endpoint, body))
            return {'choices': [{'message': {'content': '译文'}}], 'model': MODEL}
    invocation = SimpleNamespace(request=planned, user_prompt=planned.prompt,
        system_context='\n'.join(p.content for p in planned.system_instructions.parts),
        attach_system_context=True)
    context = SimpleNamespace(is_cancelled=lambda: False, emit=lambda *args: None)
    ChatCompletionService(Registry()).execute(invocation, context)
    key, endpoint, wire = calls[0]
    assert key == 'registered-translation-account' and endpoint == 'chat/completions'
    assert wire['messages'] == [
        {'role': 'system', 'content': payload['prompt']['system']},
        {'role': 'user', 'content': planned.prompt},
    ]
    assert json.loads(planned.prompt) == {
        'text': request()['text'], 'source_language': 'en',
        'target_language': 'zh-CN', 'terminology': {},
    }
    assert set(wire) == {'model', 'messages', 'thinking', 'max_tokens'}
    assert planned.session.mode == 'stateless' and not planned.metadata


def test_admitted_old_translation_recipe_retains_business_instruction(owner):
    payload = owner.prepare('a', request('deepseek'))
    payload['prompt']['version'] = 'reader-translation-google-flash-v1'
    payload['prompt']['system'] = SYSTEM
    payload['model']['settings']['system_instructions'] = asdict(SystemInstructions())
    planned = owner._plan('a', 'old-recipe', payload)
    assert planned['runtime_options']['system_prompt'] == SYSTEM


def test_preprocessing_exceeding_three_seconds_does_not_spend_network_budget(owner):
    configure(owner, 'google', before=lambda: time.sleep(3.05))
    result = ask(owner)
    assert result['provider'] == 'google' and result['total_ms'] >= 3000
    assert result['google_request_ms'] == 12 and owner.execution.submits == 0


def test_concurrent_same_key_merges_and_cancel_discards_late_result(owner):
    owner.catalog.by_name['google'].transport.entered, owner.catalog.by_name['google'].transport.release = threading.Event(), threading.Event()
    with ThreadPoolExecutor(2) as pool:
        active = pool.submit(ask, owner)
        assert owner.catalog.by_name['google'].transport.entered.wait(5)
        shared = ask(owner, 'second')
        assert shared['cache'] == 'inflight' and owner.catalog.by_name['google'].transport.calls == 1
        owner.cancel('a', shared['task_id'])
        owner.catalog.by_name['google'].transport.release.set()
        result = active.result(5)
    assert result['status'] == 'cancelled' and result['text'] is None
    assert owner.execution.submits == 0


def test_refresh_failure_keeps_good_result_and_configuration_document_miss(owner):
    first = ask(owner)
    owner.catalog.by_name['google'].transport.fail = RuntimeError('denied')
    assert ask(owner, 'refresh', refresh=True)['status'] == 'failed'
    assert ask(owner, 'cached')['task_id'] == first['task_id']
    changed = request(); changed['document']['attachment_version'] = 'v2'
    assert ask(owner, 'version', value=changed)['cache'] == 'miss'
    owner.revoked.add('a')
    with pytest.raises(PermissionError): owner.get('a', first['task_id'])


def test_accepted_before_receipt_recovers_same_execution_not_new_charge(owner):
    owner.execution.complete = False
    original_submit = owner.execution.submit
    def unknown_receipt(value): original_submit(value); raise TimeoutError('lost response')
    owner.execution.submit = unknown_receipt
    first = ask(owner, mode='deepseek')
    assert first['status'] == 'queued' and owner.execution.submits == 1
    owner.execution.submit = original_submit; owner.execution.complete = True
    assert owner.get('a', first['task_id'])['status'] == 'queued'
    assert owner._drive('a', first['task_id'], allow_start=True)['status'] == 'succeeded'
    assert owner.execution.submits == 1


def test_get_never_submits_prepared_execution_and_post_resumes_same_id(owner):
    task = owner.cache.request('a', operation_id='prepared', request=request('deepseek'))['task_id']
    plan = owner._plan('a', task, owner.cache.descriptor('a', task))
    from psycopg.types.json import Jsonb
    with owner.database.transaction() as db:
        db.execute(f"UPDATE {tasks()} SET progress=%s,payload=payload || %s WHERE kind='paper-translation' AND task_id=%s", (Jsonb({"phase":"deepseek"}), Jsonb({"request":plan}), task))
    owner.execution.complete=False
    assert owner.get('a', task)['status']=='queued'
    assert owner.execution.submits==0
    owner.execution.complete=True
    assert ask(owner, operation='prepared', mode='deepseek')['status']=='succeeded'
    assert list(owner.execution.requests)==[plan['execution_id']]


def test_deepseek_cancel_calls_owner_and_does_not_publish_success(owner):
    owner.execution.complete=False
    pending=ask(owner, mode='deepseek')
    result=owner.cancel('a', pending['task_id'])
    assert result['status']=='cancelled' and owner.execution.cancels
    owner.execution.complete=True
    assert owner.get('a',pending['task_id'])['status']=='cancelled'


def test_missing_wire_model_is_unknown_not_configured_identity(owner):
    owner.execution.status=lambda *args,**kw:dict(status='completed', result=dict(output=dict(message='done',response={})))
    result=ask(owner,mode='deepseek')
    assert result['model'] is None and result['requested_model']==MODEL


def test_configuration_and_recipe_version_are_cache_material(owner):
    first=ask(owner)
    old=owner.catalog.by_name['deepseek'].configuration
    configure(owner, 'deepseek', configuration=lambda context: {**old(context), 'revision': 2})
    assert ask(owner,'config-change')['task_id']!=first['task_id']


def test_terminal_empty_api_result_fails_instead_of_polling_forever(owner):
    owner.execution.status=lambda *args,**kw:dict(status='completed', result=dict(output=dict(message='',response={})))
    assert ask(owner,mode='deepseek')['error']['code']=='deepseek_invalid_response'


def test_manual_google_http_rejection_is_explicit_without_fallback(owner):
    from urllib.error import HTTPError
    owner.catalog.by_name['google'].transport.fail=HTTPError('https://translate.google.com',429,'rate limited',{},None)
    result=ask(owner,mode='google')
    assert '429' in result['error']['message'] and owner.execution.submits==0


def test_truncated_deepseek_output_is_not_success_cached(owner):
    owner.execution.status=lambda *a,**kw:dict(status='completed',result=dict(output=dict(message='partial',response={'choices':[{'finish_reason':'length'}]})))
    result=ask(owner,mode='deepseek')
    assert result['status']=='failed' and result['error']['code']=='deepseek_incomplete_response'
    assert ask(owner,'retry',mode='deepseek')['cache']=='miss'


def test_interrupted_google_not_misreported_as_timeout(owner):
    prepared = owner.cache.request('a', operation_id='crash', request=request())
    with owner.database.transaction() as db:
        db.execute(f"UPDATE {tasks()} SET progress=jsonb_build_object('phase','google') WHERE kind='paper-translation' AND task_id=%s", (prepared['task_id'],))
    assert owner.get('a', prepared['task_id'])['status'] == 'queued'
    result = owner._drive('a', prepared['task_id'], allow_start=True)
    assert result['error']['code'] == 'request_interrupted' and owner.execution.submits == 0


def test_real_google_transport_absolute_budget_discards_trickled_late_result():
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, size): time.sleep(.03); return b' '
    transport = GoogleTransport(opener=lambda *a, **kw: Response())
    started = time.monotonic()
    with pytest.raises(GoogleTimeout): transport.translate(request(), timeout=.08, cancelled=lambda:False)
    assert .07 <= time.monotonic() - started < .3


@pytest.mark.parametrize("cancel", [False, True])
def test_translation_waits_for_local_capacity_without_spending_network_timeout(cancel):
    from io import BytesIO
    queued, stop = threading.Event(), threading.Event()
    calls = []

    class Slot(threading.BoundedSemaphore):
        def acquire(self, *args, **kwargs):
            queued.set()
            return super().acquire(*args, **kwargs)

    def open_request(req, timeout):
        calls.append(timeout)
        response = BytesIO(b'[[["translated"]]]')
        response.status = 200
        return response

    transport = GoogleTransport(opener=open_request)
    transport.slots = Slot(1)
    with ThreadPoolExecutor(1) as executor:
        with transport.slots:
            queued.clear()
            job = executor.submit(transport.translate, request(), timeout=1, cancelled=stop.is_set)
            assert queued.wait(2)
            assert not job.done() and not calls
            if cancel:
                stop.set()
                with pytest.raises(InterruptedError):
                    job.result(2)
        if cancel:
            assert not calls
        else:
            assert job.result(2)['text'] == 'translated'
            assert calls == [1]
    assert transport.slots.acquire(blocking=False)
    transport.slots.release()


def test_native_google_late_success_cannot_overwrite_fallback(owner):
    done = threading.Event()
    class Response:
        status = 200
        consumed = False
        def __enter__(self): return self
        def __exit__(self,*args): done.set()
        def read(self,size):
            if self.consumed: return b''
            self.consumed=True; time.sleep(.1)
            return b'[[["late translation"]]]'
    configure(owner, 'google', transport=GoogleTransport(opener=lambda *a, **kw: Response()),
              budget=RequestBudget('google_timeout', .03))
    result = ask(owner)
    assert result['provider'] == 'deepseek'
    assert done.wait(1)
    assert owner.get('a', result['task_id'])['text'] == '实验使用三个样本。'


def test_durable_translation_dispatch_reauthorizes_before_progress(owner, monkeypatch):
    from management_portal.features.paper import translation_service
    from management_common.tasks import store as business_tasks_store
    from management_common.feature_contributions import contributions

    owner.execution.complete = False
    pending = ask(owner, mode="deepseek")
    task_id = pending["task_id"]
    with business_tasks_store.database().read() as db:
        row = db.execute("SELECT payload FROM tasks WHERE kind='paper-translation' AND task_id=%s",
                         (task_id,)).fetchone()
    assert row["payload"]["actor"] == "a"
    assert row["payload"]["descriptor"] == owner.cache.descriptor("a", task_id)
    monkeypatch.setattr(translation_service, "production_service", lambda: owner)
    original = owner._drive
    monkeypatch.setattr(owner, "_drive", lambda context, *a, **kw: original(context["id"], *a, **kw))
    handlers = {}
    monkeypatch.setattr("management_common.tasks.runtime.register",
                        lambda kind, run, expire, **options: handlers.update({kind: (run, expire)}))
    for component, register in contributions("business_tasks.handlers.Web"):
        if component == "paper":
            register()
    run, _ = handlers["paper-translation"]
    owner.revoked.add("a")
    with pytest.raises(PermissionError):
        run(task_id, row["payload"])
    owner.revoked.clear()
    owner.execution.complete = True
    assert run(task_id, row["payload"]) is None
    assert owner.get("a", task_id)["status"] == "succeeded"
    assert owner.execution.submits == 1


def test_reclaimed_attempt_cannot_start_google_or_publish(owner):
    from management_common.tasks.attempts import attempt_scope
    from management_common.tasks.store import current_attempt
    from management_portal.features.paper.job_ownership import OwnershipLost

    admitted = owner.cache.request('a', operation_id='stale-before-send', request=request())
    task_id = admitted['task_id']
    original, _ = owner.cache.claim('a', task_id)
    def reclaim():
        with owner.database.transaction() as db:
            db.execute(f"UPDATE {tasks()} SET lease_until=now() WHERE task_id=%s", (task_id,))
            from management_common.tasks.store import claim_one
            successor = claim_one(db, original['lease_owner'], original['kind'], task_id,
                                  owner_service='Web', lease_seconds=30)
            assert successor['attempts'] == original['attempts'] + 1
    configure(owner, 'google', before=reclaim)
    with attempt_scope(original), pytest.raises(OwnershipLost):
        owner._drive('a', task_id, allow_start=True)
    assert current_attempt() is None
    assert owner.catalog.by_name['google'].transport.calls == owner.execution.submits == 0
    assert owner.view('a', task_id)['text'] is None
