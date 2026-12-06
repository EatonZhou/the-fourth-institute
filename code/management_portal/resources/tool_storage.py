"""Tool-owned tables; explicit installation, locked writes, native JSONB records.

The registry sequence/counters remain the projection invalidation contract. No
Tool content is read from or written to the generic registry document table.
"""
from management_common.database.identifiers import quote_identifier

from contextlib import contextmanager

from management_common.location_records import located_record
from management_common.json_columns import json_text
import json
from .registry_store import get_registry_store

TABLES = {'tool': 'tool_records'}
FENCE = 'registry_tool_collections_retired'


def initialize(connection, schema):
    s = quote_identifier(schema)
    connection.execute(f"""CREATE TABLE IF NOT EXISTS {s}.tool_records (
        resource_id text PRIMARY KEY,version bigint NOT NULL CHECK(version>0),revision bigint NOT NULL,
        tool_key text,name text,document_json jsonb NOT NULL CHECK(jsonb_typeof(document_json)='object'),
        CHECK(document_json->>'resource_id' IS NOT NULL AND resource_id=document_json->>'resource_id'),
        CHECK(document_json->>'version' IS NOT NULL AND version=(document_json->>'version')::bigint),
        CHECK(tool_key IS NOT DISTINCT FROM document_json->>'tool_key'),
        CHECK(name IS NOT DISTINCT FROM document_json->>'name'),CHECK(document_json->>'resource_type'='tool'))""")
    for field in ('tool_key', 'name'):
        connection.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS tool_records_{field}_unique ON {s}.tool_records({field})')


def install_tool_storage():
    db = get_registry_store().database
    with db.install_schema() as c:
        # No startup conversion or empty-target fallback for an installed legacy DB.
        for kind in sorted(TABLES):
            c.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (db.schema+':registry:'+kind,))
        initialize(c, db.schema)


class ToolWriter:
    def __init__(self, connection, schema, kinds):
        self.connection, self.schema, self.kinds = connection, schema, kinds
        self._revisions = {}

    def _table(self, kind):
        if kind not in self.kinds: raise ValueError('Tool collection is not locked')
        return f'"{self.schema}".{TABLES[kind]}'

    def get(self, kind, identity):
        table = self._table(kind)
        row = self.connection.execute(f'SELECT document_json FROM {table} WHERE resource_id=%s',(identity,)).fetchone()
        return None if row is None else located_record(row['document_json'])

    def documents(self, kind):
        rows = self.connection.execute(f'SELECT resource_id,version,document_json FROM {self._table(kind)} ORDER BY resource_id,version').fetchall()
        return {r['resource_id']: located_record(r['document_json']) for r in rows}

    def _revision(self, kind):
        if kind not in self._revisions:
            row = self.connection.execute(f'''INSERT INTO "{self.schema}".registry_collections(collection,revision)
                VALUES (%s,nextval('"{self.schema}".registry_revision_seq'))
                ON CONFLICT(collection) DO UPDATE SET revision=excluded.revision RETURNING revision''', (kind,)).fetchone()
            self._revisions[kind] = row['revision']
        return self._revisions[kind]

    def put(self, kind, identity, document):
        table = self._table(kind)
        rid, version = document['resource_id'], document['version']
        if identity != rid or type(version) is not int or version < 1:
            raise ValueError('Tool record identity/version mismatch')
        encoded = json_text(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        stored = json.loads(encoded)
        if self.connection.execute(f'SELECT 1 FROM {table} WHERE resource_id=%s AND document_json=%s::jsonb',(rid,encoded)).fetchone():
            return
        revision = self._revision(kind)
        extra = ('tool_key','name')
        values = (rid,version,revision,*(stored.get(k) for k in extra),encoded)
        self.connection.execute(f'''INSERT INTO {table}(resource_id,version,revision,{','.join(extra)},document_json)
            VALUES (%s,%s,%s,%s,%s,%s::jsonb) ON CONFLICT(resource_id) DO UPDATE SET
            version=excluded.version,revision=excluded.revision,{','.join(k+'=excluded.'+k for k in extra)},document_json=excluded.document_json''', values)

    def delete(self, kind, identity):
        count = self.connection.execute(f'DELETE FROM {self._table(kind)} WHERE resource_id=%s',(identity,)).rowcount
        if count:self._revision(kind)
        return bool(count)


class ToolStore:
    def install(self):
        install_tool_storage()

    @property
    def database(self):
        return get_registry_store().database

    @contextmanager
    def writer(self, *kinds):
        names = sorted(set(kinds))
        if not names or set(names)-TABLES.keys():raise ValueError('Unknown Tool collection')
        database = self.database
        with database.transaction() as c:
            for kind in names:
                c.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(database.schema+':registry:'+kind,))
            writer = ToolWriter(c, database.schema, names)
            yield writer
            if writer._revisions:
                database.after_commit(get_registry_store()._revision_cache.clear)

    def get(self, kind, identity):
        with self.database.read_current() as c:return ToolWriter(c,self.database.schema,TABLES).get(kind,identity)

    def documents(self, kind):
        with self.database.read_current() as c:return ToolWriter(c,self.database.schema,TABLES).documents(kind)

    def get_many(self, kind, ids):
        if kind != 'tool':
            raise ValueError('Only current Tool records support batch lookup')
        resource_ids = list(ids)
        if not resource_ids:
            return {}
        with self.database.read_current() as connection:
            rows = connection.execute(
                'SELECT resource_id, document_json FROM tool_records WHERE resource_id=ANY(%s)',
                (resource_ids,),
            ).fetchall()
        return {r['resource_id']:located_record(r['document_json']) for r in rows}


_STORE = ToolStore()
def get_tool_store():return _STORE
