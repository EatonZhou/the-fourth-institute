"""Execution-owned per-session documentation delivery facts."""
from management_common.portal.database import _database_schema
from management_common.canonical_json import canonical_json
from management_portal.execution.agent_data.data_store import get_agent_data_store

DDL = '''
CREATE TABLE IF NOT EXISTS tool_prompt_receipts (
 session_key TEXT PRIMARY KEY, document_json JSONB NOT NULL);
'''


def database():
    return get_agent_data_store().database


def _lock_session(connection, key):
    connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                      (_database_schema('agent')+':tool_prompt:'+key,))


def get(key):
    with database().read() as c:
        row = c.execute('SELECT document_json FROM tool_prompt_receipts WHERE session_key=%s',(key,)).fetchone()
        return row['document_json'] if row else None


def _change(key, update):
    with database().transaction() as c:
        _lock_session(c, key)
        row = c.execute('SELECT document_json FROM tool_prompt_receipts WHERE session_key=%s',(key,)).fetchone()
        current = row['document_json'] if row else {}
        after = update(current)
        if after is None or (row and canonical_json(current)==canonical_json(after)):
            return False
        c.execute('''INSERT INTO tool_prompt_receipts(session_key,document_json) VALUES(%s,%s::jsonb)
            ON CONFLICT(session_key) DO UPDATE SET document_json=excluded.document_json''',
            (key,canonical_json(after)))
        return True


def delivered(key, fingerprints, generation):
    return _change(key, lambda current: {**current,'fingerprints':fingerprints,'generation':generation}
                   if current.get('generation','')==generation else None)


def compacted(key, generation):
    def update(current):
        if current.get('generation','')==generation:
            return None  # replay must not invalidate a later delivery in this generation
        return {**{k:v for k,v in current.items() if k!='fingerprints'},'generation':generation}
    return _change(key, update)
