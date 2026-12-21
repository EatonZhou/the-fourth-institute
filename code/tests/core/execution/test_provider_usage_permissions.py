"""Account use versus administration through the real ISA/PAR boundary.

:module: execution.providers
:design: decision_4527448ad07f
"""
from types import SimpleNamespace
import pytest
from management_portal import permission_system
from management_portal.execution.providers import account_probes
from management_portal.execution.accounts import setup as account_setup; from management_portal.execution import isa, service_rpc
from management_portal.execution.client import ExecutionClient
from management_portal.hatg.contracts import InstructionCall, InstructionContext
from tests.support.permission_test_support import permissions, Fact

ACTOR = 'resident_111111111111'
OTHER = 'resident_222222222222'
BACKEND = 'aibackend_0123456789ab'

@pytest.fixture
def probe(permissions, monkeypatch, tmp_path):
    permissions.place(Fact('resident', ACTOR), Fact('resident', OTHER))
    # The fixture account belongs to an AI backend that everyone may use, as a site account does.
    from management_portal.execution.accounts import backends
    from management_portal.permission_system.facts import fact_from_record
    permissions.place(fact_from_record({'resource_id':BACKEND,'grantees':['*']},'aibackend'))
    monkeypatch.setattr(backends,'account_backends',lambda ids,arguments=None:{account_id:{'aibackend':BACKEND} for account_id in ids})
    row={'account_id':'configured_fixture','provider':'claude','kind':'subscription_login',
         'enabled':True,'config':{},'route_id':'configured_fixture'}
    monkeypatch.setattr(account_setup,'account',lambda account_id: row if account_id==row['account_id'] else {**row,'account_id':account_id})
    monkeypatch.setattr(account_setup,'route',lambda row:row['route_id'])
    monkeypatch.setattr(account_setup,'signature',lambda row:{'registration_version':1})
    monkeypatch.setattr(account_setup,'catalog',lambda row:{'default_model':'fixture-model'})
    monkeypatch.setattr(account_setup.provider_updates,'runtime_available',lambda provider:True)
    monkeypatch.setattr(account_setup.provider_updates,'STATE_ROOT',tmp_path)
    for provider in ('claude','codex','antigravity','kimi'):
        definition=SimpleNamespace(account_probe=account_setup.account_probe(provider), operations={'turn'},
            accepts_routes=True,validate_settings=lambda *a:None,
            runtime_adapter=lambda:SimpleNamespace(defaults=lambda *a:{}))
        monkeypatch.setitem(account_setup.AGENT_PROVIDERS,provider,definition)
    from management_portal.execution.providers import service_units as portal_service_units
    from management_portal.execution.accounts import hosting as account_hosting; from management_portal.execution.providers.codex import api_accounts as codex_api_accounts
    maintenance=[]
    def forbidden(*args,**kwargs):
        maintenance.append('unexpected')
        pytest.fail('ordinary account use must not maintain services or native configuration')
    monkeypatch.setattr(portal_service_units,'start_claude_service',forbidden)
    monkeypatch.setattr(portal_service_units,'start_kimi_service',forbidden)
    monkeypatch.setattr(account_hosting,'start_codex_instance',forbidden)
    monkeypatch.setattr(codex_api_accounts,'refresh',forbidden)
    requests=[];snapshots={}
    def submit(request):
        requests.append(request)
        snapshots[request.execution_id]={'execution_id':request.execution_id,'status':'completed',
            'request':{'actor':request.actor,'metadata':request.metadata},
            'result':{'output':{'message':'fixture reply','model':'fixture-model'}}}
        return {'execution_id':request.execution_id}
    server=SimpleNamespace(scheduler=SimpleNamespace(snapshot=lambda execution_id,**kwargs:snapshots[execution_id]))
    service=SimpleNamespace(submit=submit,status=lambda execution_id,**kwargs:service_rpc.execution_status(server,{'execution_id':execution_id,**kwargs}))
    monkeypatch.setattr(account_setup,'ExecutionClient',lambda:ExecutionClient(service=service))
    kernel=isa.build_kernel()
    def call(name,actor=ACTOR,**args):
        return kernel.execute(InstructionCall(name,args),InstructionContext(caller=actor,entry='harness'))
    return SimpleNamespace(row=row,call=call,requests=requests,snapshots=snapshots,maintenance=maintenance)

@pytest.mark.parametrize(('provider','kind'),[
    ('claude','subscription_login'),('codex','subscription_login'),
    ('codex','api_profile'),('antigravity','subscription_login'),('kimi','service')])
def test_resident_checks_configured_account_without_backend_management(probe,permissions,provider,kind):
    probe.row.update(provider=provider,kind=kind)
    assert not permissions.holds(ACTOR,'@manage',BACKEND)
    assert permission_system.allows(ACTOR,'ListProviderAccounts')
    assert permission_system.allows(ACTOR,'GetProviderAccountSetup',{'account_id':probe.row['account_id']})
    result=probe.call('CheckProviderAccount',account_id=probe.row['account_id'],model='fixture-model')
    assert result.status=='committed',result
    request,=probe.requests
    assert request.actor==ACTOR and request.session.backend_route_id==probe.row['route_id']
    assert request.metadata['provider_account_check']['account_id']==probe.row['account_id']
    assert not probe.maintenance
    read=probe.call('GetProviderAccountCheck',account_id=probe.row['account_id'],execution_id=request.execution_id)
    assert read.status=='committed' and read.result['check']['passed'],read
    other=probe.call('GetProviderAccountCheck',actor=OTHER,account_id=probe.row['account_id'],execution_id=request.execution_id)
    assert other.status=='failed',other
    wrong=probe.call('GetProviderAccountCheck',account_id='other_fixture',execution_id=request.execution_id)
    assert wrong.status=='failed',wrong


def test_account_configuration_and_login_remain_management(probe,permissions):
    for name in ('GetProviderAccountConfiguration','UpdateProviderAccountConfiguration',
                 'CreateProviderAccountLogin','UpdateProviderAccountRegistration'):
        assert not permission_system.allows(ACTOR,name,{'account_id':probe.row['account_id']})
    result=probe.call('GetProviderAccountConfiguration',account_id=probe.row['account_id'])
    assert result.status=='failed' and result.error['details']['reason']=='no_permit',result
    assert not probe.requests


def test_probe_denial_revocation_and_current_configuration_are_preserved(probe,permissions,monkeypatch):
    first=probe.call('CheckProviderAccount',account_id=probe.row['account_id'],model='fixture-model')
    assert first.status=='committed',first
    rid=first.result['execution_id']
    monkeypatch.setattr(account_setup,'signature',lambda row:{'registration_version':2})
    stale=probe.call('GetProviderAccountCheck',account_id=probe.row['account_id'],execution_id=rid)
    assert stale.status=='committed' and not stale.result['check']['passed'] and not stale.result['check']['configuration_current']
    permissions.deny(ACTOR,BACKEND,'CheckProviderAccount')
    denied=probe.call('CheckProviderAccount',account_id=probe.row['account_id'],model='fixture-model')
    assert denied.status=='failed' and denied.error['details']['reason']=='denied'
    assert len(probe.requests)==1
    permissions.deny(ACTOR,BACKEND,'GetProviderAccountCheck')
    read=probe.call('GetProviderAccountCheck',account_id=probe.row['account_id'],execution_id=rid)
    assert read.status=='failed' and read.error['details']['reason']=='denied'


def test_unready_account_does_not_bootstrap_or_submit(probe,monkeypatch):
    monkeypatch.setattr(account_setup.provider_updates,'runtime_available',lambda provider:False)
    result=probe.call('CheckProviderAccount',account_id=probe.row['account_id'],model='fixture-model')
    assert result.status=='failed' and result.error['details']['reason']=='account.runtime_missing',result
    assert not probe.requests and not probe.maintenance


@pytest.mark.parametrize('denied_configuration',[False,True])
def test_service_bootstrap_requires_current_configuration_permission(probe,permissions,monkeypatch,denied_configuration):
    from management_portal.execution.providers import service_units as portal_service_units
    monkeypatch.setattr(account_probes.sys,'platform','linux')
    permissions.grant(ACTOR,BACKEND,'@manage')
    if denied_configuration:
        permissions.deny(ACTOR,BACKEND,'UpdateProviderAccountConfiguration')
    assert permission_system.allows(ACTOR,'UpdateProviderAccountConfiguration',
        {'account_id':probe.row['account_id']}) is not denied_configuration
    monkeypatch.setattr(portal_service_units,'start_claude_service',lambda:probe.maintenance.append('start'))
    monkeypatch.setattr(account_probes,'_started_claude_catalog',lambda row,catalog:{'default_model':'fixture-model'})
    result=probe.call('CheckProviderAccount',account_id=probe.row['account_id'],model='fixture-model')
    assert result.status=='committed',result
    assert probe.maintenance==([] if denied_configuration else ['start'])
    assert len(probe.requests)==1


def test_disabled_account_never_submits_or_bootstraps(probe):
    probe.row['enabled']=False
    result=probe.call('CheckProviderAccount',account_id=probe.row['account_id'],model='fixture-model')
    assert result.status=='failed',result
    assert not probe.requests and not probe.maintenance
