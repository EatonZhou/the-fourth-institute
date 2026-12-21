"""Reader translation: private admission, fenced recipe transitions and publication."""
from management_common.tasks import store as task_store
from management_common.feature_contributions import contribution

from management_common.runtime_configuration import configuration as process_configuration
import json
import re

from psycopg.types.json import Jsonb
from management_common.tasks.attempts import attempt_scope
from management_common.tasks.store import current_attempt
from .job_records import OwnershipLost
from .state_schema import database as state_database
from .reader_annotations import Conflict
from . import job_records
from .translation_cache import TranslationCache
from .translation_google import GoogleTransport
from .translation_kimi_api import configuration as kimi_api_configuration
from .translation_engines import Result, SYSTEM, deepseek_configuration, direction_instruction, reader_engines
from .translation_recipes import CURRENT, TranslationConfigurationUnavailable, admitted_recipe, failure_chain


class ReaderTranslationService:
    def __init__(self, *, authenticate, authorize_document, configuration, execution,
                 google=None, google_timeout=3.0, deepseek_timeout=60.0, before_google=None, kimi_configuration=None,
                 recipes=None, engines=None):
        self.authenticate, self.authorize_document = authenticate, authorize_document
        self.configuration, self.execution = configuration, execution
        self.kimi_configuration = kimi_configuration
        self.google = google or GoogleTransport()
        if not .01 <= google_timeout <= 30 or not 1 <= deepseek_timeout <= 300:
            raise ValueError('invalid translation request budget')
        self.google_timeout, self.deepseek_timeout = google_timeout, deepseek_timeout
        self.before_google = before_google
        self.recipes = dict(CURRENT if recipes is None else recipes)
        self.engines = reader_engines(self) if engines is None else engines
        self.cache = TranslationCache(authenticate=authenticate, prepare=self.prepare,
                                      authorize_access=self.authorize)
        self.database = self.cache.database

    def prepare(self, context, request):
        allowed = {'text', 'source_language', 'target_language', 'mode', 'document'}
        if not isinstance(request, dict) or set(request) != allowed:
            raise ValueError('complete translation request required')
        if not isinstance(request['text'], str) or not request['text'].strip() or len(request['text'].encode()) > 16000:
            raise ValueError('text must contain 1..16000 UTF8 bytes')
        for name in ('source_language', 'target_language'):
            if not isinstance(request[name], str) or not re.fullmatch(r'[a-zA-Z]{2,8}(?:-[a-zA-Z0-9]{2,8})*', request[name]):
                raise ValueError('invalid language code')
        if not isinstance(request['mode'], str) or request['mode'] not in self.recipes:
            raise ValueError('invalid translation mode')
        recipe = self.recipes[request['mode']]
        document = request['document']
        if not isinstance(document, dict) or set(document) not in (
                {'paper_id', 'attachment_id', 'attachment_version'}, {'article_id', 'pdf_version'}):
            raise ValueError('Reader document required')
        if any(not isinstance(v, str) or not v or len(v) > 256 for v in document.values()):
            raise ValueError('invalid document descriptor')
        actor = self.authenticate(context)
        self.authorize_document(context, document)
        instruction = (direction_instruction(request['source_language'], request['target_language'])
                       if recipe.directional else SYSTEM)
        config = {}
        for step in recipe.steps:
            try:
                settings = self.engines[step.engine].prepare(context, instruction)
            except TranslationConfigurationUnavailable:
                if not step.slot:
                    raise
                settings = None
            if step.slot:
                config[step.slot] = settings
            else:
                config.update(settings)
        return dict(text=request['text'], source_language=request['source_language'],
            target_language=request['target_language'],
            model=dict(service='reader-translation', model=recipe.mode, settings=json.loads(json.dumps(config)),
                       revision=recipe.version),
            prompt=dict(version=recipe.version, system=instruction),
            terminology=dict(version='none-v1', terms={}),
            context=dict(document=document, google_timeout=self.google_timeout,
                         deepseek_timeout=self.deepseek_timeout),
            access=dict(kind='private', actor=actor))

    def authorize(self, context, payload):
        # Rechecked on hits, polling, before model submission and result publication.
        self.authenticate(context)
        self.authorize_document(context, payload['context']['document'])

    def request(self, context, *, operation_id, request, refresh=False):
        lineage = context.get("lineage_id", "") if isinstance(context, dict) else ""
        value = self.cache.request(context, operation_id=operation_id, request=request, refresh=refresh,
                                   lineage_id=lineage)
        if value['status'] in ('succeeded', 'failed', 'cancelled'):
            return self._present(value, cache=value['cache'])
        result = self._drive(context, value['task_id'], cache=value['cache'], allow_start=True)
        return {**result, 'cache': value['cache']}

    def _state(self, task):
        with self.database.read() as db:
            row = db.execute(f"""SELECT progress,payload,cancel_requested_at FROM {job_records.tasks()}
                WHERE kind='paper-translation' AND task_id=%s""", (task,)).fetchone()
        if not row:
            raise KeyError("translation task missing")
        progress, facts, cancel = row
        return {"ready": progress.get("ready", False), "phase": progress.get("phase", "new"),
                "submitted": progress.get("submitted", False),
                "cancel": bool(cancel), "google_request_ms": progress.get("google_request_ms"),
                "request": facts.get("request"), "previous_request": facts.get("previous_request"),
                "fallback_reason": facts.get("fallback_reason")}

    def _save(self, task, token, *, progress=None, facts=None):
        with self.database.transaction() as db:
            job_records.lock_attempt(db, token)
            task_store.record(db, "paper-translation", task, merge={"progress": progress or {}, "payload": facts or {}})

    def _complete(self, context, task, token, *, text=None, error=None, outcome=None):
        # Serialize cancel acceptance with terminal publication; lock stays local
        # to this owner and surrounds only its own short database operation.
        with self.database.transaction() as db:
            job_records.lock_attempt(db, token)
            state = self._state(task)
            elapsed = db.execute(f"""SELECT EXTRACT(EPOCH FROM clock_timestamp()-created_at)*1000
                FROM {job_records.tasks()} WHERE kind='paper-translation' AND task_id=%s""", (task,)).fetchone()[0]
            outcome = dict(outcome or {})
            # Only the result column owns translated text, including when a
            # cancellation wins the race with a successful provider response.
            outcome.pop("text", None)
            if state["previous_request"]:
                previous = failure_chain(state["fallback_reason"])[-1]
                outcome['fallback'] = {'from': previous['source'], 'to': state['phase'],
                    'reason': previous['reason'], 'previous_execution_id': state["previous_request"]['execution_id']}
            outcome.update(google_request_ms=state["google_request_ms"], total_ms=float(elapsed))
            if state["cancel"]: error = {'code': 'cancelled', 'message': 'Translation cancelled'}
            outcome['error'] = error
            value = self.cache.finish(context, task, token, result=text, error=True if error else None, outcome=outcome)
        return self._present(value)

    def _drive(self, context, task, *, cache='operation', allow_start=False):
        current = self.cache.get(context, task)
        if current['status'] in ('succeeded', 'failed', 'cancelled'):
            return self._present(current, cache=cache)
        if not allow_start:
            state = self._state(task)
            if state['phase'] == 'new' and not state['cancel']:
                return self._present(current, cache=cache)
        claimed = self.cache.claim(context, task, lease_seconds=360)
        if not claimed: return self.view(context, task, cache=cache)
        token, payload = claimed
        inline = current_attempt() is None
        try:
            with attempt_scope(token):
                result = self._drive_claimed(context, task, token, payload, allow_start)
        finally:
            if inline:
                with self.cache.database.transaction() as db:
                    job_records.release(db, token)

        return result if result is not None else self.view(context, task, cache=cache)

    def _drive_claimed(self, context, task, token, payload, allow_start):
        state = self._state(task)
        try:
            if state['cancel']:
                if state['request']:
                    with job_records.effect_guard(token, database=self.database):
                        self.execution.cancel(state['request']['execution_id'], actor=self.authenticate(context),
                                              reason='Reader translation cancelled')
                raise InterruptedError('cancelled')
            recipe = admitted_recipe(payload, self.recipes)
            if not recipe:
                return self._complete(context, task, token, error={
                    'code': 'unknown_recipe', 'message': '无法恢复此版本的翻译任务，请重新提交。'})
            step = recipe.resume(state['phase'])
            if step.resume_only and not state['request']:
                return self._complete(context, task, token, error={
                    'code': 'request_interrupted', 'message': '历史翻译任务缺少原执行记录，请重新提交。'})
            while True:
                engine = self.engines[step.engine]
                if self.cache.stopped(context, task):
                    raise InterruptedError('cancelled')
                if engine.direct:
                    # An unbound external call has no receipt we can safely replay.
                    if state['phase'] == step.engine and not state.get('ready'):
                        return self._complete(context, task, token, error={
                            'code': 'request_interrupted',
                            'message': engine.label + '请求中断，结果尚未确认；请显式重试翻译。'})
                    if not allow_start:
                        return None
                    self._save(task, token, progress={'phase': step.engine, 'ready': False})
                    engine.before()
                    if self.cache.stopped(context, task):
                        raise InterruptedError('cancelled')
                    with job_records.effect_guard(token, database=self.database):
                        pass
                    result = engine.run(payload, lambda: self.cache.stopped(context, task))
                else:
                    result = self._execute(context, task, token, payload, step, state, allow_start)
                    if result is None:
                        return None
                following = recipe.following(step, result.rejection)
                if following is None:
                    if result.progress:
                        self._save(task, token, progress=result.progress)
                    error = result.error
                    if not result.text and not error:
                        error = {'code': step.engine + '_failed',
                                 'message': self._failure_message(task, step.engine, result.reason)}
                    return self._complete(context, task, token, text=result.text, outcome=result.outcome, error=error)
                if not allow_start:
                    return None
                if self.cache.stopped(context, task):
                    raise InterruptedError('cancelled')
                chain = failure_chain(state['fallback_reason'])
                chain.append({'source': step.engine, 'reason': result.rejection})
                facts = {'fallback_reason': json.dumps(chain)}
                if following.settings(payload) is None:
                    self._save(task, token, progress=result.progress, facts=facts)
                    return self._complete(context, task, token, error={
                        'code': following.engine + '_unavailable',
                        'message': self._failure_message(task, following.engine, 'configuration_unavailable')})
                # Save the rejection and next phase together. A bound execution
                # is replaced atomically; an unbound step can plan after recovery.
                if state['request']:
                    facts.update(previous_request=state['request'], request=None)
                    if not self.engines[following.engine].direct:
                        facts['request'] = self._plan(context, task, payload, following)
                self._save(task, token, progress={**result.progress, 'phase': following.engine,
                                                  'submitted': False, 'ready': True}, facts=facts)
                state = self._state(task)
                step = following
        except InterruptedError:
            return self._complete(context, task, token, error={'code': 'cancelled', 'message': '翻译已取消。'})

    def _plan(self, context, task, payload, step=None):
        recipe = admitted_recipe(payload, self.recipes)
        if step is None:
            step = next(s for s in recipe.steps if not self.engines[s.engine].direct)
        return self.engines[step.engine].plan(self.authenticate(context), task, payload, step, recipe)

    def _execute(self, context, task, token, payload, step, state, allow_start):
        from management_portal.execution.contracts import ExecutionRequest
        if not state['request']:
            try:
                state['request'] = self._plan(context, task, payload, step)
            except Conflict:
                raise
            except (KeyError, TypeError, ValueError):
                return Result(error={'code': step.engine + '_failed',
                                     'message': self.engines[step.engine].label + '翻译尚未准备好，请稍后重试。'})
            self._save(task, token, progress={'phase': step.engine}, facts={'request': state['request']})
        request = ExecutionRequest.from_payload(state['request'])
        try:
            if not state['submitted'] and allow_start:
                if self.cache.stopped(context, task):
                    raise InterruptedError('cancelled')
                with job_records.effect_guard(token, database=self.database):
                    self.execution.submit(request)
                self._save(task, token, progress={'submitted': True})
            snapshot = self.execution.status(request.execution_id, actor=request.actor, include_events=False)
        except (OwnershipLost, PermissionError, Conflict, InterruptedError):
            raise
        except Exception:
            # Unknown acceptance: never infer rejection or change execution_id.
            return None
        return self.engines[step.engine].interpret(step.engine, request, snapshot)

    def _failure_message(self, task, source, reason):
        chain = failure_chain(self._state(task)["fallback_reason"]) + [{'source':source,'reason':reason}]
        labels = {key: engine.label for key, engine in self.engines.items()}
        reasons = {'timeout':'请求超时','read_timeout':'响应等待超时，是否已生成尚不明确',
                   'connection_refused':'连接被拒绝，未开始生成','configuration_unavailable':'翻译配置不可用',
                   'unknown':'未能确认生成结果，已停止自动降级'}
        parts=[]
        for item in chain:
            why=item['reason']
            if why.startswith('http_'):
                code=why[5:]
                why=('请求限流' if code=='429' else '额度不足' if code=='402' else '上游拒绝请求')+'（HTTP '+code+'）'
            else: why=reasons.get(why,'请求失败，尚未确认结果')
            parts.append(labels.get(item['source'],'翻译服务')+'：'+why)
        return '；'.join(parts)+'。本次翻译未完成，请稍后重试。'

    def view(self, context, task, *, cache='operation'):
        return self._present(self.cache.get(context, task), cache=cache)

    @staticmethod
    def _present(value, *, cache='operation'):
        outcome = value.pop('outcome', {})
        error = outcome.get('error')
        if value['status'] == 'failed' and not error:
            error = {'code':'translation_failed', 'message':'翻译未完成，请稍后重试。'}
        value.update(error=error, cache=cache, provider=outcome.get('provider'), model=outcome.get('model'),
            google_request_ms=outcome.get('google_request_ms'), total_ms=outcome.get('total_ms'))
        if error and error['code'] == 'cancelled': value['status'] = 'cancelled'
        for field in ('model_source', 'requested_model', 'execution_id', 'fallback'):
            if field in outcome: value[field] = outcome[field]
        return value

    def get(self, context, task): return self.view(context, task)

    def cancel(self, context, task):
        value = self.cache.require_execution_owner(context, task)
        if value['status'] in ('succeeded', 'failed', 'cancelled'): return self._present(value)
        with self.database.transaction() as db:
            task_store.record(db, "paper-translation", task, match=task_store.Match(states=task_store.OPEN_STATES), cancelled_at=task_store.NOW, touch=False)
        return self._drive(context, task)


def run_task(task_id, payload):
    from management_common.principal.principal_core import actor_principal
    principal = actor_principal(payload["actor"])
    context = {"type": "agent" if principal.kind == "resident" else "user", "id": principal.id,
               "lineage_id": payload.get("lineage_id", "")}
    result = production_service()._drive(context, task_id, allow_start=True)
    return 1 if result["status"] in {"queued", "running"} else None


def cancel_task(task_id, payload):
    if payload.get("actor"):
        return run_task(task_id, payload)


def expire_task(task_id, payload, reason):
    with state_database().transaction() as db:
        row = db.execute("SELECT cache_key FROM reader_translation_tasks WHERE task_id=%s", (task_id,)).fetchone()
        if not row:
            return
        outcome = {"error": {"code": "deadline", "message": str(reason)}}
        kind = "paper-translation"
        attempt = current_attempt()
        if attempt is None:
            attempt = (job_records.claim_now(db, kind, task_id, 60, expired=True)
                       or job_records.claim_now(db, kind, task_id, 60))
            if attempt is None:
                return
        if (attempt["kind"], attempt["task_id"]) != (kind, task_id):
            raise OwnershipLost("Wrong translation expiry attempt")
        job_records.lock_attempt(db, attempt)
        job_records.change(db, "translation", task_id, {"status": "error", "error": str(reason)})
        db.execute("UPDATE reader_translation_tasks SET outcome=%s WHERE task_id=%s", (Jsonb(outcome), task_id))


_production = None


def authorize_translation_document(actor, document):
    if 'article_id' in document:
        matches = contribution('resource.article_pdf_version_matches')
        if matches is None:
            raise KeyError('Article PDF support is not installed')
        if not matches(actor=actor, article_id=document['article_id'], expected_version=document['pdf_version']):
            raise Conflict('Compiled Article PDF changed')
    else:
        from .reader_service import production_service as reader_service
        reader_service().resolve_attachment(actor, document)


def production_service():
    global _production
    if _production is None:
        from management_portal.web.page_api_auth import authorize
        from management_portal.execution.service import ExecutionService
        from management_portal.execution.providers.ai_provider_registry import shared_ai_provider_registry
        def authenticate(context):
            from management_common.principal.principal_core import actor_principal
            from management_portal.web.web_accounts import _portal_user_allowed
            actor = authorize(context)
            if actor_principal(actor).kind == 'user' and not _portal_user_allowed(actor): raise PermissionError('account disabled')
            return actor
        def configuration(context):
            authenticate(context)
            return deepseek_configuration(shared_ai_provider_registry)
        _production = ReaderTranslationService(authenticate=authenticate,
            authorize_document=lambda context, doc: authorize_translation_document(authenticate(context), doc),
            configuration=configuration, execution=ExecutionService(),
            kimi_configuration=lambda context: kimi_api_configuration(shared_ai_provider_registry),
            google_timeout=float(process_configuration().option('PORTAL_PAPER_GOOGLE_TIMEOUT_SECONDS')))
    return _production
