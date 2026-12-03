"""Physical projection writes follow changed rows, with the full projection as oracle.

:module: platform.core
"""
import pytest
import json
from management_portal.execution.chat import position_index as index
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.agent_data import data_traces as agent_data_traces
from tests.support.chat_position_index_test_support import _message


def instrument(c):
    c.execute('CREATE TEMP TABLE projection_writes (tab text, op text, kind text) ON COMMIT DROP')
    c.execute("""CREATE FUNCTION pg_temp.count_projection_write() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN INSERT INTO projection_writes VALUES(TG_TABLE_NAME,TG_OP,
      COALESCE(to_jsonb(NEW),to_jsonb(OLD))->>'source_kind'); RETURN NULL; END $$""")
    for table in ['chat_message_positions','chat_actor_activity']:
        c.execute(f'CREATE TRIGGER count_projection_write AFTER INSERT OR UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION pg_temp.count_projection_write()')


def counts(c):
    return {(r['tab'],r['op'],r['kind']):r['n'] for r in c.execute('SELECT tab,op,kind,count(*) n FROM projection_writes GROUP BY 1,2,3').fetchall()}


def oracle(c, trace):
    expected=c.execute('WITH wanted('+','.join(index.POSITION_COLUMNS)+') AS ('+index.SEGMENT_ROWS+' UNION ALL '+index.NOTICE_ROWS+') SELECT * FROM wanted ORDER BY source_kind,source_id',(trace,trace)).fetchall()
    actual=c.execute("SELECT "+",".join(index.POSITION_COLUMNS)+" FROM chat_positions WHERE sequence_id=%s AND source_kind<>'sync' ORDER BY source_kind,source_id",(trace,)).fetchall()
    assert actual==expected
    expected_activity=c.execute('WITH wanted(sequence_key,actor,latest_at) AS ('+index._ACTIVITY_ROWS+index._ACTIVITY_GROUP+') SELECT * FROM wanted ORDER BY actor',(index.RELAYED_COPY_PATTERN,trace,trace)).fetchall()
    assert c.execute('SELECT * FROM chat_actor_activity WHERE sequence_key=sequence_key_of(%s) ORDER BY actor',(trace,)).fetchall()==expected_activity
    assert index.current(c,trace)


@pytest.mark.parametrize('size',[10,100])
def test_unchanged_refresh_and_incremental_replay_write_nothing(size):
    store=AgentDataStore();resident='resident_delta_budget'
    for i in range(size): store.display_chat_message(resident,{**_message('m'+str(i)),'author_id':'sample_admin'})
    store.display_chat_message(resident,{**_message('notice',role='system'),'author_id':'agent_harness'})
    trace=store.trace_sequence_id(resident)
    with store.database.transaction() as c:
        instrument(c)
        index.refresh_sequence(c,trace)
        rows=c.execute("SELECT source_kind,source_id FROM chat_positions WHERE sequence_id=%s AND source_kind<>'sync'",(trace,)).fetchall()
        index.upsert_segments(c,trace,[r['source_id'] for r in rows if r['source_kind']=='segment'])
        index.upsert_notices(c,trace,[r['source_id'] for r in rows if r['source_kind']=='notice'])
        oracle(c,trace)
        assert counts(c)=={}


def test_edit_remove_clear_and_rollback_keep_oracle_and_only_changed_rows():
    store=AgentDataStore();resident='resident_delta_changes'
    for i in range(20): store.display_chat_message(resident,{**_message('m'+str(i)),'author_id':'sample_admin'})
    trace=store.trace_sequence_id(resident)
    with store.database.transaction() as c:
        instrument(c)
        store.update_chat_message(resident,'m0',{**_message('m0',text='edited'),'author_id':'sample_admin'})
        oracle(c,trace)
        non_sync={key:n for key,n in counts(c).items() if key[0]=='chat_message_positions' and key[2]!='sync'}
        assert sum(non_sync.values())==2
        before=c.execute('SELECT * FROM chat_positions WHERE sequence_id=%s ORDER BY source_kind,source_id',(trace,)).fetchall()
        with pytest.raises(RuntimeError,match='rollback'):
            with c.raw.transaction():
                member=store.sequence_segment_ids(trace)[-1]
                agent_data_traces.remove_trace_member(c,trace,member)
                oracle(c,trace)
                raise RuntimeError('rollback')
        assert c.execute('SELECT * FROM chat_positions WHERE sequence_id=%s ORDER BY source_kind,source_id',(trace,)).fetchall()==before
        agent_data_traces.remove_trace_member(c,trace,store.sequence_segment_ids(trace)[-1])
        oracle(c,trace)
        store.clear_chat(resident,actor_ref='sample_admin')
        oracle(c,trace)


def test_order_swap_updates_only_moved_rows_and_keeps_sync():
    store=AgentDataStore();resident='resident_delta_order'
    for i in range(10): store.display_chat_message(resident,_message('m'+str(i)))
    trace=store.trace_sequence_id(resident)
    with store.database.transaction() as c:
        instrument(c)
        c.execute('SELECT 1 FROM sequences WHERE sequence_id=%s FOR UPDATE',(trace,))
        c.execute('UPDATE sequence_segments SET ordinal=100+ordinal WHERE sequence_id=%s AND ordinal IN (1,10)',(trace,))
        c.execute('UPDATE sequence_segments SET ordinal=111-ordinal WHERE sequence_id=%s AND ordinal>100',(trace,))
        agent_data_traces.touch_sequence(c,trace,'portal')
        index.refresh_sequence(c,trace)
        oracle(c,trace)
        writes={key:n for key,n in counts(c).items() if key[0]=='chat_message_positions' and key[2]!='sync'}
        assert writes=={('chat_message_positions','UPDATE','segment'):2}


def test_withdraw_latest_activity_retreats_then_clear_removes_it():
    store=AgentDataStore();resident='resident_delta_activity'
    for i in range(2):
        store.display_chat_message(resident,{**_message('m'+str(i)),'author_id':'sample_admin',
            'created_at':f'2026-10-12T0{i}:00:00Z'})
    trace=store.trace_sequence_id(resident)
    with store.database.transaction() as c:
        instrument(c)
        agent_data_traces.remove_trace_member(c,trace,store.sequence_segment_ids(trace)[-1])
        oracle(c,trace)
        activity={key:n for key,n in counts(c).items() if key[0]=='chat_actor_activity'}
        assert activity=={('chat_actor_activity','UPDATE',None):1}
        assert str(c.execute('SELECT latest_at FROM chat_actor_activity WHERE sequence_key=sequence_key_of(%s)',(trace,)).fetchone()['latest_at']).startswith('2026-10-12 00:00:00')
        store.clear_chat(resident,actor_ref='sample_admin')
        oracle(c,trace)
        assert c.execute('SELECT count(*) n FROM chat_actor_activity WHERE sequence_key=sequence_key_of(%s)',(trace,)).fetchone()['n']==0


def test_full_rebuild_reference_matches_delta_with_physical_counts(record_testsuite_property):
    """Execute the former full rebuild as an independent SQL oracle in the fixture."""
    store=AgentDataStore();resident='resident_delta_reference'
    for i in range(100): store.display_chat_message(resident,{**_message('m'+str(i)),'author_id':'sample_admin'})
    trace=store.trace_sequence_id(resident)
    with store.database.transaction() as c:
        instrument(c)
        c.execute("DELETE FROM chat_message_positions WHERE sequence_key=sequence_key_of(%s) AND source_kind<>'sync'",(trace,))
        c.execute('INSERT INTO chat_message_positions '+index.COLUMNS+' '+index.storage_rows(index.SEGMENT_ROWS),(trace,))
        c.execute('INSERT INTO chat_message_positions '+index.COLUMNS+' '+index.storage_rows(index.NOTICE_ROWS),(trace,))
        c.execute('DELETE FROM chat_actor_activity WHERE sequence_key=sequence_key_of(%s)',(trace,))
        c.execute('INSERT INTO chat_actor_activity(sequence_key,actor,latest_at) '+index._ACTIVITY_ROWS+index._ACTIVITY_GROUP,(index.RELAYED_COPY_PATTERN,trace,trace))
        old=counts(c)
        assert old=={('chat_message_positions','DELETE','segment'):100,
                    ('chat_message_positions','INSERT','segment'):100,
                    ('chat_actor_activity','DELETE',None):1,
                    ('chat_actor_activity','INSERT',None):1}
        before=c.execute('SELECT * FROM chat_positions WHERE sequence_id=%s ORDER BY source_kind,source_id',(trace,)).fetchall()
        c.execute('DELETE FROM projection_writes')
        index.refresh_sequence(c,trace)
        oracle(c,trace)
        assert c.execute('SELECT * FROM chat_positions WHERE sequence_id=%s ORDER BY source_kind,source_id',(trace,)).fetchall()==before
        assert counts(c)=={}
        record_testsuite_property('projection_physical_row_writes',json.dumps({
            'reference_full_refresh':[{'table':k[0],'operation':k[1],'kind':k[2],'rows':v} for k,v in old.items()],
            'delta_refresh':[], 'method':'isolated PostgreSQL AFTER ROW trigger; identical canonical rows/activity'}))


def physical_rows(store, trace):
    """Observe committed tuple identity, not same-transaction xmin equality."""
    with store.database.readonly_snapshot() as c:
        rows=c.execute("SELECT "+",".join(index.POSITION_COLUMNS)+",occurrence_version AS tuple_version FROM chat_positions WHERE sequence_id=%s AND source_kind<>'sync' ORDER BY source_kind,source_id",(trace,)).fetchall()
    return {(r['source_kind'],r['source_id']):dict(r) for r in rows}


def stable_unchanged(before,after):
    stable=[]
    for key in before.keys() & after.keys():
        old={k:v for k,v in before[key].items() if k!='tuple_version'}
        new={k:v for k,v in after[key].items() if k!='tuple_version'}
        if old==new:
            assert before[key]['tuple_version']==after[key]['tuple_version'], old['message_id']
            stable.append(old['message_id'])
    return set(stable)


def all_pages(store,resident):
    messages=[];ordinal=None
    while True:
        page=store.read_chat_message_page(resident,limit=2,**({'before_ordinal':ordinal} if ordinal is not None else {}))
        messages[:0]=[m['message_id'] for m in page['messages']]
        ordinal=page['next_before_ordinal']
        if ordinal is None:return messages


def test_committed_append_sparse_edit_and_retry_preserve_unchanged_xmin():
    store=AgentDataStore();resident='resident_f2_committed'
    for i in range(6):store.display_chat_message(resident,_message('m'+str(i)))
    trace=store.trace_sequence_id(resident);before=physical_rows(store,trace)
    store.display_chat_message(resident,_message('m6'))
    after=physical_rows(store,trace)
    assert stable_unchanged(before,after)=={f'm{i}' for i in range(6)}
    assert len(after)==7
    revised=_message('m2',text='edited')
    store.update_chat_message(resident,'m2',revised)
    edited=physical_rows(store,trace)
    assert stable_unchanged(after,edited)=={'m0','m1','m3','m4','m5','m6'}
    store.update_chat_message(resident,'m2',revised)
    store.display_chat_message(resident,_message('m6'))
    with store.database.transaction() as c:
        c.execute('SELECT 1 FROM sequences WHERE sequence_id=%s FOR UPDATE',(trace,))
        index.refresh_sequence(c,trace);oracle(c,trace)
    assert physical_rows(store,trace)==edited
    assert all_pages(store,resident)==[f'm{i}' for i in range(7)]
    assert store.chat.message_agent_ids_many(['m2'])=={'m2':[resident]}


def test_middle_move_and_delete_preserve_finally_unchanged_xmin():
    store=AgentDataStore();resident='resident_f2_middle'
    for i in range(6):store.display_chat_message(resident,_message('m'+str(i)))
    store.display_chat_message(resident,_message('notice',role='system'))
    trace=store.trace_sequence_id(resident);before=physical_rows(store,trace)
    ids={row['message_id']:row['source_id'] for row in before.values()}
    assert store.place_in_trace_before(resident,ids['m3'],[ids['m1']],actor_ref='sample_admin')
    after=physical_rows(store,trace)
    assert stable_unchanged(before,after)=={'m0','m4','m5','notice'}
    assert all_pages(store,resident)==['m0','m3','m1','m2','m4','m5','notice']
    assert not store.place_in_trace_before(resident,ids['m3'],[ids['m1']],actor_ref='sample_admin')
    assert physical_rows(store,trace)==after
    with store.database.transaction() as c:
        c.execute('SELECT 1 FROM sequences WHERE sequence_id=%s FOR UPDATE',(trace,))
        agent_data_traces.remove_trace_member(c,trace,ids['m2']);oracle(c,trace)
    deleted=physical_rows(store,trace)
    assert stable_unchanged(after,deleted)=={'m0','m3','m1'}
    assert all_pages(store,resident)==['m0','m3','m1','m4','m5','notice']


def test_committed_repair_and_failed_edit_retry_preserve_survivors():
    store=AgentDataStore();resident='resident_f2_repair'
    for i in range(5):store.display_chat_message(resident,_message('m'+str(i)))
    trace=store.trace_sequence_id(resident);before=physical_rows(store,trace)
    with pytest.raises(RuntimeError,match='abort'):
        with store.database.transaction():
            store.update_chat_message(resident,'m1',_message('m1',text='not committed'))
            raise RuntimeError('abort')
    assert physical_rows(store,trace)==before
    with store.database.transaction() as c:
        c.execute('SELECT 1 FROM sequences WHERE sequence_id=%s FOR UPDATE',(trace,))
        c.execute("DELETE FROM chat_message_positions WHERE sequence_key=sequence_key_of(%s) AND message_id='m1'",(trace,))
        c.execute("UPDATE sequences SET updated_by_actor_ref='older-writer' WHERE sequence_id=%s",(trace,))
    damaged=physical_rows(store,trace)
    assert all_pages(store,resident)==['m0','m1','m2','m3','m4']
    repaired=physical_rows(store,trace)
    assert stable_unchanged(damaged,repaired)=={'m0','m2','m3','m4'}
    with store.database.transaction() as c:index.bring_current(c,trace);oracle(c,trace)
    assert physical_rows(store,trace)==repaired
    store.update_chat_message(resident,'m1',_message('m1',text='committed retry'))
    assert stable_unchanged(repaired,physical_rows(store,trace))=={'m0','m2','m3','m4'}


def test_concurrent_edit_and_append_share_trace_lock_and_committed_read():
    import threading
    from concurrent.futures import ThreadPoolExecutor
    store=AgentDataStore();resident='resident_f2_concurrent'
    for i in range(4):store.display_chat_message(resident,_message('m'+str(i)))
    trace=store.trace_sequence_id(resident);before=physical_rows(store,trace)
    ready,release,attempting,done=[threading.Event() for _ in range(4)]
    def edit():
        with store.database.transaction() as c:
            c.execute('SELECT 1 FROM sequences WHERE sequence_id=%s FOR UPDATE',(trace,))
            store.update_chat_message(resident,'m1',_message('m1',text='concurrent edit'))
            ready.set();assert release.wait(4)
    def append():
        attempting.set();store.display_chat_message(resident,_message('m4'));done.set()
    with ThreadPoolExecutor(2) as pool:
        editing=pool.submit(edit)
        try:
            assert ready.wait(3);appending=pool.submit(append);assert attempting.wait(2);assert not done.wait(.1)
            assert physical_rows(store,trace)==before
            assert all_pages(store,resident)==['m0','m1','m2','m3']
        finally:release.set()
        editing.result(4);appending.result(4)
    after=physical_rows(store,trace)
    assert stable_unchanged(before,after)=={'m0','m2','m3'}
    assert all_pages(store,resident)==['m0','m1','m2','m3','m4']
    with store.database.transaction() as c:oracle(c,trace)


def test_compound_move_rolls_back_and_repairs_lagging_trace(monkeypatch):
    from management_portal.execution.agent_data import data_trace_edits
    store=AgentDataStore();resident='resident_f2_move_rollback'
    for i in range(6):store.display_chat_message(resident,_message('m'+str(i)))
    trace=store.trace_sequence_id(resident);before=physical_rows(store,trace)
    ids={r['message_id']:r['source_id'] for r in before.values()}
    original=data_trace_edits.insert_trace_member
    def fail(*args,**kwargs):
        original(*args,**kwargs)
        raise RuntimeError('move before projection commit')
    with monkeypatch.context() as patch:
        patch.setattr(data_trace_edits,'insert_trace_member',fail)
        with pytest.raises(RuntimeError,match='projection commit'):
            store.place_in_trace_before(resident,ids['m3'],[ids['m1']],actor_ref='sample_admin')
    assert physical_rows(store,trace)==before
    assert all_pages(store,resident)==[f'm{i}' for i in range(6)]
    with store.database.transaction() as c:
        c.execute('SELECT 1 FROM sequences WHERE sequence_id=%s FOR UPDATE',(trace,))
        c.execute("DELETE FROM chat_message_positions WHERE sequence_key=sequence_key_of(%s) AND message_id='m1'",(trace,))
        c.execute("UPDATE sequences SET updated_by_actor_ref='old writer' WHERE sequence_id=%s",(trace,))
    with store.database.transaction() as c:
        instrument(c)
        store.place_in_trace_before(resident,ids['m3'],[ids['m1']],actor_ref='sample_admin')
        oracle(c,trace)
        physical={key:n for key,n in counts(c).items() if key[0]=='chat_message_positions' and key[2]!='sync'}
        assert physical=={('chat_message_positions','UPDATE','segment'):2,('chat_message_positions','INSERT','segment'):1}
    repaired=physical_rows(store,trace)
    assert stable_unchanged(before,repaired)=={'m0','m4','m5'}
    assert all_pages(store,resident)==['m0','m3','m1','m2','m4','m5']
