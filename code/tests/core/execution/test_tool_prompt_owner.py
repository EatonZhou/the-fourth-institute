from concurrent.futures import ThreadPoolExecutor
import threading
import pytest
from management_portal.execution.resident import tool_prompt_store as owner


def test_generation_replay_unknown_values_and_no_change_revision():
    with owner.database().transaction() as c:
        c.execute("INSERT INTO tool_prompt_receipts VALUES('session',91,%s::jsonb)", ('{"generation":"g1","fingerprints":{"a":"old"},"opaque":{"false":false,"empty":null}}',))
        c.execute('INSERT INTO tool_prompt_revision VALUES(1,100)')
    assert owner.compacted('session','g2')
    assert not owner.delivered('session',{'a':'stale'},'g1')
    assert owner.delivered('session',{'a':'new'},'g2')
    with owner.database().read() as c:before=c.execute("SELECT xmin::text,revision FROM tool_prompt_receipts WHERE session_key='session'").fetchone()
    assert not owner.compacted('session','g2')
    assert not owner.delivered('session',{'a':'new'},'g2')
    with owner.database().read() as c:after=c.execute("SELECT xmin::text,revision FROM tool_prompt_receipts WHERE session_key='session'").fetchone()
    assert before==after
    assert owner.get('session')['opaque']=={'false':False,'empty':None}
    with pytest.raises(RuntimeError):
        with owner.database().transaction():
            owner.compacted('session','rolled-back')
            raise RuntimeError('rollback')
    assert owner.get('session')['generation']=='g2'


def test_delayed_delivery_waits_for_generation_commit():
    owner.delivered('session',{'a':'old'},'')
    held,release=threading.Event(),threading.Event()
    def compact():
        with owner.database().transaction():
            owner.compacted('session','g2');held.set();assert release.wait(3)
    with ThreadPoolExecutor(2) as pool:
        c=pool.submit(compact);assert held.wait(2)
        d=pool.submit(owner.delivered,'session',{'a':'late'},'')
        assert owner.get('session')['generation']==''
        release.set();c.result(3);assert d.result(3) is False
    assert owner.get('session')=={'generation':'g2'}


def test_compaction_commit_failure_and_older_event_replay(monkeypatch):
    from dataclasses import replace
    from tests.support.agent_data_projection_test_support import _turn_request,_runtime_session
    from management_portal.execution.agent_data.data_projection_state import ExecutionProjection
    from management_portal.execution.agent_data.data_session_capture import SessionCapture
    from management_portal.execution.resident import tool_prompt
    store=owner.get_agent_data_store();rid='resident_atomic_receipt'
    request=replace(_turn_request(rid),metadata={'resident_id':rid})
    session=_runtime_session(request,'atomic')
    native=store.ensure_provider_session(provider='codex',backend_route_id='zero',backend_session_id='atomic',agent_id=rid,actor_ref='sample_admin')
    store.begin_execution(execution_id=request.execution_id,agent_id=rid,actor_ref='sample_admin',provider='codex',started_at='2026-11-30T00:00:00Z')
    store.bind_execution_provider_session(request.execution_id,provider_session_ref=native['provider_session_ref'])
    projection=ExecutionProjection(request=request,session=session,agent_id=rid,input_segment_id='',effective_input_segment_id='',provider='codex',provider_session_ref=native['provider_session_ref'],backend_session_id='atomic',backend_route_id='zero')
    capture=SessionCapture(store);key=tool_prompt._session_key(rid,'codex','zero','atomic')
    def persist(ref,body):return capture.persist_compaction(projection,content={'replacement_history':[{'type':'message','role':'user','content':body}]},created_at='2026-11-30T00:00:00Z',provider_compaction_ref=ref)
    original=tool_prompt.compacted
    def fail(*args):raise RuntimeError('receipt unavailable')
    monkeypatch.setattr(tool_prompt,'compacted',fail)
    with pytest.raises(RuntimeError):persist('c1','first')
    assert store.session_compaction(native['provider_session_ref'],'c1',agent_id=rid) == ''
    assert owner.get(key) is None
    monkeypatch.setattr(tool_prompt,'compacted',original)
    first,_=persist('c1','first');owner.delivered(key,{'a':'first'},first)
    assert persist('c1','first')[1] is False
    assert owner.get(key)['fingerprints']=={'a':'first'}
    second,_=persist('c2','second');owner.delivered(key,{'a':'second'},second)
    persist('c1','first')
    assert owner.get(key)=={'generation':second,'fingerprints':{'a':'second'}}
