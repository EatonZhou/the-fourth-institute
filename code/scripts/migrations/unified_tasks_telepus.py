"""Migrate the two channel outboxes in the caller's offline transaction."""
from datetime import timedelta

from psycopg.types.json import Jsonb

from management_common.portal.database import _database_schema
from management_portal.features.telepus.postgres import schema_name
from management_portal.features.telepus.outbound_tasks import TELEGRAM, WEIXIN, transport_item


def migrate(connection):
    if connection.autocommit and connection.info.transaction_status.name == 'IDLE':
        raise ValueError('Telepus migration requires a transaction')
    schema = '"' + _database_schema(schema_name()) + '"'
    tasks = '"' + _database_schema('business_tasks') + '".tasks'
    migrated = {}
    for relation, convert in [('telegram_reply_outbox', _telegram), ('outbound_queue', _weixin)]:
        old = schema + '.' + relation
        if connection.execute('SELECT to_regclass(%s) AS relation', (old,)).fetchone()['relation']:
            connection.execute(f'LOCK TABLE {old} IN ACCESS EXCLUSIVE MODE')
            migrated[relation] = connection.execute(f'SELECT count(*) AS n FROM {old}').fetchone()['n']
            convert(connection, old, tasks, schema)
            kind = TELEGRAM if relation == 'telegram_reply_outbox' else WEIXIN
            missing = connection.execute(f'''SELECT 1 FROM {old} o WHERE NOT EXISTS (
                    SELECT 1 FROM {tasks} t WHERE t.kind=%s AND t.task_id=o.id::text
                    AND t.owner_service='Web' AND t.order_key=o.chat_id) LIMIT 1''', (kind,)).fetchone()
            if missing:
                raise ValueError(f'Unmapped Telepus rows in {relation}')
            connection.execute(f'DROP TABLE {old}')
    return migrated


def _telegram(c, old, tasks, schema):
    last = {}
    for row in c.execute(f'SELECT * FROM {old} ORDER BY sequence').fetchall():
        task_id, chat, deadline = row['id'], row['chat_id'], row['deadline_at']
        item = transport_item(row['item'])
        payload = {'chat_id': chat, 'telegram_user_id': row['telegram_user_id'], 'item': item}
        # Legacy chunks are rendered snapshots. They cannot be re-split against
        # a newer conversation or treated as chunk zero of the original reply.
        subject = (item.get('link') or {}).get('resident_id', '')
        accepted = deadline - timedelta(days=1)
        if chat in last:
            accepted = max(accepted, last[chat]+timedelta(microseconds=1))
        last[chat] = accepted
        current = c.execute(f'SELECT * FROM {tasks} WHERE kind=%s AND task_id=%s FOR UPDATE',
                            (TELEGRAM, task_id)).fetchone()
        if current and current['payload'] not in ({}, payload):
            raise ValueError(f'Conflicting Telegram task {task_id}')
        failed = row['failed_reason']
        if not failed and current and current['state'] == 'running':
            # The old sender did not persist a pre-dispatch checkpoint. A live
            # legacy claim with no receipt could already have reached Telegram.
            failed = 'Legacy Telegram send receipt unavailable'
        if not current:
            c.execute(f"""INSERT INTO {tasks}(kind,task_id,owner_service,payload,deadline_at,next_attempt_at)
                          VALUES (%s,%s,'Web',%s,%s,now())""", (TELEGRAM, task_id, Jsonb(payload), deadline))
        c.execute(f"""UPDATE {tasks} SET payload=%s, owner_service='Web', subject=%s, actor=%s, order_key=%s,
                  created_at=%s, deadline_at=%s, next_attempt_at=least(next_attempt_at,%s), updated_at=now(), state=CASE WHEN %s THEN 'failed' ELSE state END,
                  lease_owner=CASE WHEN %s THEN NULL ELSE lease_owner END,
                  lease_until=CASE WHEN %s THEN NULL ELSE lease_until END,
                  last_error=coalesce(%s,last_error), ended_at=CASE WHEN %s THEN coalesce(ended_at,now()) ELSE ended_at END
                  WHERE kind=%s AND task_id=%s""",
                  (Jsonb(payload), subject, row['portal_actor'], chat, accepted, deadline, deadline,
                   failed is not None, failed is not None, failed is not None, failed, failed is not None,
                   TELEGRAM, task_id))
    # Sending used to delete its outbox record after acknowledging the remote
    # receipt, before the old scanner fenced and acknowledged its own task.
    c.execute(f"""UPDATE {tasks} t SET state='succeeded', ended_at=now(), lease_owner=NULL, lease_until=NULL,
              updated_at=now() WHERE kind=%s AND state IN ('queued','running','expiring') AND payload='{{}}'
              AND NOT EXISTS(SELECT 1 FROM {old} o WHERE o.id=t.task_id)""", (TELEGRAM,))


def _weixin(c, old, tasks, schema):
    rows = c.execute(f"""SELECT q.*,coalesce(a.portal_actor,s.portal_actor,'') AS actor
            FROM {old} q LEFT JOIN {schema}.weixin_accounts a ON 'weixin:'||a.ilink_bot_id=q.chat_id
            LEFT JOIN {schema}.chat_state s ON s.chat_id=q.chat_id ORDER BY q.id""").fetchall()
    last = {}
    for row in rows:
        if row['channel'] != 'weixin':
            raise ValueError('Unexpected outbound channel')
        task_id = str(row['id'])
        item = transport_item(row['item'])
        retry = item.pop('retry_at', None)
        failures = item.pop('failures', 0)
        item.pop('queue_key', None)
        state, error, result = 'queued', '', {}
        if row['manual']:
            if not item.get('segments') or not item.get('part'):
                raise ValueError(f'Unknown Weixin continuation {task_id}')
            item['base_part'] = item['part']
            # The recorded segments begin at the next /more action; every
            # earlier segment used the original numeric client-id prefix.
            result = {'send_id': task_id, 'next_part': item['part']}
            state = 'succeeded'
        if not row['actor']:
            state, error = 'failed', 'binding_changed'
        chat = row['chat_id']
        accepted = row['created_at']
        progress = {}
        if chat in last and accepted <= last[chat]:
            progress['source_created_at'] = accepted.isoformat()
            accepted = last[chat] + timedelta(microseconds=1)
        last[chat] = accepted
        payload = {'chat_id': chat, 'item': item}
        inserted = c.execute(f"""INSERT INTO {tasks}(kind,task_id,owner_service,subject,actor,order_key,
            payload,state,progress,result_ref,attempts,last_error,created_at,updated_at,ended_at,deadline_at,next_attempt_at)
            VALUES (%s,%s,'Web',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,CASE WHEN %s THEN now() END,
                    %s,coalesce(to_timestamp(%s::double precision),%s)) ON CONFLICT DO NOTHING""",
            (WEIXIN, task_id, (item.get('link') or {}).get('resident_id',''), row['actor'], row['chat_id'],
             Jsonb(payload), state, Jsonb(progress), Jsonb(result), failures, error, accepted, accepted,
             state != 'queued', row['created_at']+timedelta(days=7), retry, row['created_at']))
        if not inserted.rowcount:
            raise ValueError(f'Conflicting Weixin task {task_id}')
