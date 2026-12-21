"""Shared test fixtures for paper translation service."""

from dataclasses import asdict
import pytest
from management_portal.execution.prompt.agent_prompt_context import material_task_instructions
from management_portal.features.paper.translation_service import ReaderTranslationService
from management_portal.features.paper.translation_engines import MODEL, SYSTEM


def request(mode='auto'):
    return dict(text='The experiment uses three samples.', source_language='en', target_language='zh-CN',
        mode=mode, document=dict(paper_id='paper-test', attachment_id='attachment-test', attachment_version='v1'))


class FakeExecution:
    def __init__(self): self.requests = {}; self.submits = 0; self.complete = True; self.cancels = []
    def submit(self, value):
        if value.execution_id in self.requests: assert self.requests[value.execution_id] == value
        else: self.submits += 1; self.requests[value.execution_id] = value
    def status(self, execution_id, **kwargs):
        if not self.complete: return {'status':'running'}
        return dict(status='completed', result=dict(output=dict(message='实验使用三个样本。', response={'model':MODEL})))
    def cancel(self, execution_id, **kwargs): self.cancels.append(execution_id)


class FakeGoogle:
    def __init__(self): self.calls = 0; self.fail = None; self.entered = None; self.release = None
    def translate(self, payload, *, timeout, cancelled):
        self.calls += 1
        if self.entered: self.entered.set(); assert self.release.wait(8)
        if cancelled(): raise InterruptedError()
        if self.fail: raise self.fail
        return dict(text='该实验使用三个样本。', provider='google', model='translate_a/single:gtx',
                    model_source='service_algorithm', google_request_ms=12)


@pytest.fixture
def owner():
    revoked = set()
    def authenticate(context):
        if context not in ('a','b') or context in revoked: raise PermissionError('disabled')
        return context
    def authorize(context, document):
        authenticate(context)
        if document['attachment_version'] not in ('v1', 'v2'): raise PermissionError()
    svc = ReaderTranslationService(authenticate=authenticate, authorize_document=authorize,
        configuration=lambda _: dict(api_id="deepseek_primary", revision=1, system_instructions=asdict(material_task_instructions(SYSTEM))),
        execution=FakeExecution(), google=FakeGoogle())
    svc.revoked = revoked
    return svc


def ask(owner, operation='first', mode='auto', actor='a', refresh=False, value=None):
    return owner.request(actor, operation_id=operation, request=value or request(mode), refresh=refresh)
