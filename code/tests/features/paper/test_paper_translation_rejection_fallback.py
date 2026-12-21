"""
:module: workflow.paper
"""
import urllib.error
import pytest
from tests.support.paper_translation_service_test_support import owner, ask
from management_portal.features.paper.translation_engines import chat_rejection
from tests.support.paper_translation_auto_chain_test_support import failure

@pytest.mark.parametrize('status',[402,429])
def test_google_known_rejection_uses_deepseek(owner,status):
    owner.catalog.by_name['google'].transport.fail=urllib.error.HTTPError('https://example.invalid',status,'rejected',{},None)
    result=ask(owner)
    assert result['status']=='succeeded' and result['provider']=='deepseek'
    assert owner.catalog.by_name['google'].transport.calls==1 and owner.execution.submits==1

@pytest.mark.parametrize('status',[402,403,429])
@pytest.mark.parametrize('code',['','insufficient_quota','quota_exceeded','rate_limit_exceeded'])
def test_recorded_deepseek_rejection_admits_kimi(status,code):
    assert chat_rejection(failure('http_error',status,code=code))=='http_'+str(status)

def test_unknown_response_timeout_does_not_charge_next_source():
    assert chat_rejection(failure('read_timeout')) is None


def test_google_connection_refused_falls_back(owner):
    owner.catalog.by_name['google'].transport.fail=urllib.error.URLError(ConnectionRefusedError('refused'))
    assert ask(owner)['provider']=='deepseek'

def test_all_stages_rejected_explains_each_in_chinese(owner):
    from tests.support.paper_translation_auto_chain_test_support import setup
    setup(owner, failure('http_error',429))
    owner.catalog.by_name['google'].transport.fail=urllib.error.HTTPError('https://example.invalid',429,'rejected',{},None)
    owner.execution.status=lambda *a,**kw:failure('http_error',429)
    result=ask(owner)
    assert result['status']=='failed' and owner.execution.submits==2
    message=result['error']['message']
    assert all(name+'：' in message for name in ['Google','DeepSeek','Kimi'])
    assert '限流' in message and 'no automatic fallback' not in message

@pytest.mark.parametrize('status',[401,403])
@pytest.mark.parametrize('code',['permission_denied','cancelled'])
def test_portal_denial_never_bypassed_even_with_forged_http_status(status,code):
    assert chat_rejection(failure('http_error',status,code=code)) is None


def test_expiry_clears_inflight_key_and_preserves_first_failure(owner):
    from management_portal.features.paper import translation_service
    owner.execution.complete = False
    first = ask(owner, mode="deepseek")
    translation_service.expire_task(first["task_id"], {}, "deadline")
    translation_service.expire_task(first["task_id"], {}, "late callback")
    assert owner.get("a", first["task_id"])["error"]["message"] == "deadline"
    retry = ask(owner, "retry", mode="deepseek")
    assert retry["task_id"] != first["task_id"]
