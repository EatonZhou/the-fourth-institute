"""Legacy outbound work keeps its identity and in-chat order through the offline upgrade."""
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from management_common.portal.database import _database_schema, portal_database_url
from management_common.tasks import store as tasks
from management_portal.features.telepus.outbound_tasks import TELEGRAM, WEIXIN
from scripts.migrations.unified_tasks_telepus import migrate


def test_upgrade_keeps_chunk_receipts_waiting_parts_and_failed_history():
    tasks.install()
    schema = '"' + _database_schema('telepus') + '"'
    table = '"' + _database_schema('business_tasks') + '".tasks'
    now = datetime.now(timezone.utc)
    with psycopg.connect(portal_database_url(), row_factory=dict_row) as c:
        with c.transaction(force_rollback=True):
            c.execute(f'CREATE SCHEMA IF NOT EXISTS {schema}')
            c.execute(f'CREATE TABLE {schema}.telegram_reply_outbox(id text PRIMARY KEY,sequence bigint,chat_id text,'
                      'telegram_user_id text,portal_actor text,item jsonb,deadline_at timestamptz,failed_reason text)')
            c.execute(f'CREATE TABLE {schema}.outbound_queue(id bigint PRIMARY KEY,channel text,chat_id text,item jsonb,'
                      'manual boolean,created_at timestamptz)')
            c.execute(f'CREATE TABLE IF NOT EXISTS {schema}.weixin_accounts(ilink_bot_id text, portal_actor text)')
            c.execute(f'CREATE TABLE IF NOT EXISTS {schema}.chat_state(chat_id text, portal_actor text)')
            c.execute(f"INSERT INTO {schema}.weixin_accounts(ilink_bot_id,portal_actor) VALUES ('bot','alice')")
            for task_id, seq, error in [('old-b', 1, None), ('old-a', 2, None), ('old-f', 3, 'binding_changed'), ('old-run',4,None)]:
                c.execute(f'INSERT INTO {schema}.telegram_reply_outbox VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                          (task_id, seq, '42', 'u', 'alice', Jsonb({'text':task_id}), now+timedelta(days=1), error))
            c.execute(f"INSERT INTO {table}(kind,task_id,owner_service,payload,deadline_at) "
                      "VALUES (%s,'delivered','Web','{}',%s)", (TELEGRAM,now))
            c.execute(f"INSERT INTO {table}(kind,task_id,owner_service,payload,state,lease_owner,lease_until,deadline_at) "
                      "VALUES (%s,'old-run','Web','{}','running','old-web',%s,%s)", (TELEGRAM,now,now+timedelta(days=1)))
            for tid, manual, item in [(27,False,{'text':'later'}),
                                      (29,True,{'part':1,'segments':['remainder'],'segment_total':2})]:
                c.execute(f'INSERT INTO {schema}.outbound_queue VALUES(%s,%s,%s,%s,%s,%s)',
                          (tid,'weixin','weixin:bot',Jsonb(item),manual,now))
            assert migrate(c) == {'telegram_reply_outbox':4,'outbound_queue':2}
            assert migrate(c) == {}
            for relation in ('telegram_reply_outbox','outbound_queue'):
                assert not c.execute('SELECT to_regclass(%s) AS found',(schema+'.'+relation,)).fetchone()['found']
            job = tasks.claim_one(c, 'test-web', TELEGRAM, 'old-b', owner_service='Web', lease_seconds=30)
            assert job and job['payload']['item']['text'] == 'old-b' and job['actor'] == 'alice'
            assert tasks.claim_one(c, 'competing', TELEGRAM, 'old-a', owner_service='Web', lease_seconds=30) is None
            assert tasks.read_task(c, TELEGRAM, 'delivered')['state']=='succeeded'
            assert tasks.read_task(c, TELEGRAM, 'old-f')['last_error']=='binding_changed'
            assert tasks.read_task(c, TELEGRAM,'old-run')['last_error']=='Legacy Telegram send receipt unavailable'
            assert tasks.read_task(c, WEIXIN, '27')['created_at']==now
            manual = tasks.read_task(c, WEIXIN,'29')
            assert manual['result_ref']=={'next_part':1,'send_id':'29'}
            assert manual['payload']['item']['base_part']==1
