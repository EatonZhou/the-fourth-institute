"""
:module: workflow.paper
"""
import urllib.error
import pytest
from tests.support.paper_translation_service_test_support import owner, ask
from management_portal.features.paper.translation_service import ReaderTranslationService
from tests.support.paper_translation_auto_chain_test_support import failure

@pytest.mark.parametrize('status',[402,429])
def test_google_known_rejection_uses_deepseek(owner,status):
    owner.google.fail=urllib.error.HTTPError('https://example.invalid',status,'rejected',{},None)
    result=ask(owner)
    assert result['status']=='succeeded' and result['provider']=='deepseek'
    assert owner.google.calls==1 and owner.execution.submits==1

@pytest.mark.parametrize('status',[402,403,429])
@pytest.mark.parametrize('code',['','insufficient_quota','quota_exceeded','rate_limit_exceeded'])
def test_recorded_deepseek_rejection_admits_kimi(status,code):
    assert ReaderTranslationService._fallback_reason(failure('http_error',status,code=code))=='http_'+str(status)

def test_unknown_response_timeout_does_not_charge_next_source():
    assert ReaderTranslationService._fallback_reason(failure('read_timeout')) is None


def test_google_connection_refused_falls_back(owner):
    owner.google.fail=urllib.error.URLError(ConnectionRefusedError('refused'))
    assert ask(owner)['provider']=='deepseek'

def test_all_stages_rejected_explains_each_in_chinese(owner):
    from tests.support.paper_translation_auto_chain_test_support import setup
    setup(owner, failure('http_error',429))
    owner.google.fail=urllib.error.HTTPError('https://example.invalid',429,'rejected',{},None)
    owner.execution.status=lambda *a,**kw:failure('http_error',429)
    result=ask(owner)
    assert result['status']=='failed' and owner.execution.submits==2
    message=result['error']['message']
    assert all(name+'：' in message for name in ['Google','DeepSeek','Kimi'])
    assert '限流' in message and 'no automatic fallback' not in message

@pytest.mark.parametrize('status',[401,403])
@pytest.mark.parametrize('code',['permission_denied','cancelled'])
def test_portal_denial_never_bypassed_even_with_forged_http_status(status,code):
    assert ReaderTranslationService._fallback_reason(failure('http_error',status,code=code)) is None


def test_continuation_failure_is_observable_and_allows_explicit_retry(owner, monkeypatch, caplog):
    from management_portal.features.paper import translation_service as service
    calls = []
    class ImmediateThread:
        def __init__(self, *, target, **kwargs): self.target = target
        def start(self): self.target()
    def unavailable(context, task, **kwargs):
        calls.append((context, task))
        raise PermissionError('private credential detail')
    monkeypatch.setattr(service.threading, 'Thread', ImmediateThread)
    monkeypatch.setattr(owner, '_drive', unavailable)
    owner._continue('a', 'retained-task')
    assert 'retained-task' not in owner._continuations
    owner._continue('a', 'retained-task')
    assert calls == [('a', 'retained-task'), ('a', 'retained-task')]
    assert owner.execution.submits == owner.google.calls == 0
    assert 'retained-task' in caplog.text and 'PermissionError' in caplog.text
    assert 'private credential detail' not in caplog.text
