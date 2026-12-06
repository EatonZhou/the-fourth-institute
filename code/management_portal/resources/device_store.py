"""Device identity owner. Installation is explicit; reads never repair storage.

Opaque payload fields and producer labels are retained. Business validation and
permissions stay in device_identity_backend and its provider. The lock key is
stable across versions; only external maintenance manages transitional mirrors.
"""
from management_common.database.identifiers import quote_identifier

from contextlib import contextmanager

from .registry_store import get_registry_store
from management_common.location_records import located_record
from management_common.json_columns import json_text

TABLE = 'device_records'


def database():
    return get_registry_store().database


def initialize(connection, schema):
    schema = quote_identifier(schema)
    connection.execute(f'CREATE TABLE IF NOT EXISTS {schema}.registry_collections (collection text PRIMARY KEY, revision bigint NOT NULL)')
    connection.execute(f'''CREATE TABLE IF NOT EXISTS {schema}.{TABLE} (
        device_id TEXT PRIMARY KEY, device_kind TEXT, revision BIGINT NOT NULL,
        document_json JSONB NOT NULL CHECK(jsonb_typeof(document_json)='object'),
        CHECK(device_kind IS NOT DISTINCT FROM document_json->>'device_kind'))''')
    connection.execute(f"INSERT INTO {schema}.registry_collections(collection,revision) VALUES('device',0) ON CONFLICT DO NOTHING")


def install():
    db = database()
    with db.install_schema() as connection:
        initialize(connection, db.schema)


class Writer:
    def __init__(self, connection, schema):
        self.connection = connection
        self.schema = quote_identifier(schema)
        self._revision = None

    def get(self, device_id):
        row = self.connection.execute(f'SELECT document_json FROM {self.schema}.{TABLE} WHERE device_id=%s', (device_id,)).fetchone()
        return located_record(row['document_json']) if row else None

    def documents(self):
        return {row['device_id']: located_record(row['document_json']) for row in self.connection.execute(
            f'SELECT device_id,document_json FROM {self.schema}.{TABLE} ORDER BY device_id')}

    def _next_revision(self):
        if self._revision is None:
            self._revision = self.connection.execute(f"""INSERT INTO {self.schema}.registry_collections AS current(collection, revision)
                VALUES ('device', 1) ON CONFLICT(collection) DO UPDATE
                SET revision=current.revision+1 RETURNING revision""").fetchone()['revision']
        return self._revision

    def put(self, device_id, document):
        encoded = json_text(document, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        if self.connection.execute(f'SELECT 1 FROM {self.schema}.{TABLE} WHERE device_id=%s AND document_json=%s::jsonb', (device_id, encoded)).fetchone():
            return False
        self.connection.execute(f'''INSERT INTO {self.schema}.{TABLE}(device_id,device_kind,revision,document_json)
            VALUES(%s,(%s::jsonb)->>'device_kind',%s,%s::jsonb) ON CONFLICT(device_id) DO UPDATE SET
            device_kind=excluded.device_kind,revision=excluded.revision,document_json=excluded.document_json''',
            (device_id, encoded, self._next_revision(), encoded))
        return True

    def delete(self, device_id):
        if self.get(device_id) is None:
            return False
        self._next_revision()
        self.connection.execute(f'DELETE FROM {self.schema}.{TABLE} WHERE device_id=%s', (device_id,))
        return True


@contextmanager
def writer():
    db = database()
    with db.transaction() as connection:
        connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                           (db.schema + ':registry:device',))
        yield Writer(connection, db.schema)


def snapshot():
    db = database()
    with db.readonly_snapshot() as connection:
        row = connection.execute("SELECT revision FROM registry_collections WHERE collection='device'").fetchone()
        return (int(row['revision']) if row else 0, Writer(connection, db.schema).documents())


def revision():
    with database().read_current() as connection:
        row = connection.execute("SELECT revision FROM registry_collections WHERE collection='device'").fetchone()
    return int(row['revision']) if row else 0


def get(device_id):
    db = database()
    with db.read_current() as connection:
        return Writer(connection, db.schema).get(device_id)


def documents():
    return snapshot()[1]
