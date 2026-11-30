"""Execution-owned per-session documentation delivery facts.

The advisory lock name is a stable writer ABI retained from the original
producer. It is not a Resource read/write dependency or a migration mode.
All writers take it before reading generation, including mixed-version ones.
"""
from management_common.portal.database import _database_schema
from management_common.canonical_json import canonical_json
from management_portal.execution.agent_data.data_store import get_agent_data_store

DDL = '''
CREATE TABLE IF NOT EXISTS tool_prompt_receipts (
 session_key TEXT PRIMARY KEY, revision BIGINT NOT NULL, document_json JSONB NOT NULL);
CREATE TABLE IF NOT EXISTS tool_prompt_revision (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision BIGINT NOT NULL);
'''


def database():
    return get_agent_data_store().database


def lock(connection):
    connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                      (_database_schema('resource_registry')+':registry:resident_tool_prompt_receipts',))


def get(key):
    with database().read() as c:
        row = c.execute('SELECT document_json FROM tool_prompt_receipts WHERE session_key=%s',(key,)).fetchone()
        return row['document_json'] if row else None


def _change(key, update):
    with database().transaction() as c:
        lock(c)
        row = c.execute('SELECT document_json FROM tool_prompt_receipts WHERE session_key=%s',(key,)).fetchone()
        current = row['document_json'] if row else {}
        after = update(current)
        if after is None or (row and canonical_json(current)==canonical_json(after)):
            return False
        revision = c.execute('''INSERT INTO tool_prompt_revision VALUES(1,1)
            ON CONFLICT(singleton) DO UPDATE SET revision=tool_prompt_revision.revision+1
            RETURNING revision''').fetchone()['revision']
        c.execute('''INSERT INTO tool_prompt_receipts VALUES(%s,%s,%s::jsonb)
            ON CONFLICT(session_key) DO UPDATE SET revision=excluded.revision,document_json=excluded.document_json''',
            (key,revision,canonical_json(after)))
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
