"""Notice classification requests and durable invocation progress.

Content and revision facts belong to Notice Board. The stable advisory key
serializes callers; external maintenance alone manages transitional mirrors.
"""

from contextlib import contextmanager
import json
from management_common.portal.database import _database_schema
from .store import database as notice_database
from management_common.location_records import located_record
from management_common.json_columns import json_text

COLLECTION = "notice_board_classification"
TABLE = "classification_jobs"


def initialize(c, schema):
    s = '"' + schema.replace('"', '""') + '"'
    c.execute(f"""CREATE TABLE IF NOT EXISTS {s}.{TABLE}(
        post_id TEXT PRIMARY KEY,status TEXT NOT NULL,revision BIGINT NOT NULL,document_json JSONB NOT NULL,
        CHECK(jsonb_typeof(document_json)='object'),
        CHECK(document_json->>'post_id' IS NOT NULL AND post_id=document_json->>'post_id'),
        CHECK(document_json->>'status' IS NOT NULL AND jsonb_typeof(document_json->'status')='string' AND status=document_json->>'status'))""")

    c.execute(
        f"CREATE TABLE IF NOT EXISTS {s}.classification_revision(singleton INTEGER PRIMARY KEY CHECK(singleton=1),revision BIGINT NOT NULL)"
    )
    c.execute(
        f"INSERT INTO {s}.classification_revision VALUES(1,0) ON CONFLICT DO NOTHING"
    )


def database():
    return notice_database().database


def lock(c, source_schema):
    c.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
        (source_schema + ":registry:" + COLLECTION,),
    )


def install():
    with database().install_schema() as c:
        initialize(c, database().schema)


class Writer:
    def __init__(self, connection):
        self.connection = connection
        self.revision = None

    def get(self, post_id):
        r = self.connection.execute(
            f"SELECT document_json FROM {TABLE} WHERE post_id=%s", (post_id,)
        ).fetchone()
        return located_record(r["document_json"]) if r else None

    def documents(self):
        return {
            r["post_id"]: located_record(r["document_json"])
            for r in self.connection.execute(
                f"SELECT post_id,document_json FROM {TABLE} ORDER BY post_id"
            )
        }

    def put(self, post_id, document):
        if post_id != document["post_id"] or not isinstance(document["status"], str):
            raise ValueError("Classification identity/status mismatch")
        encoded = json_text(
            document, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        if self.connection.execute(
            f"SELECT 1 FROM {TABLE} WHERE post_id=%s AND document_json=%s::jsonb",
            (post_id, encoded),
        ).fetchone():
            return
        if self.revision is None:
            self.revision = self.connection.execute(
                f"""INSERT INTO classification_revision(singleton, revision)
                    SELECT 1, COALESCE(MAX(revision), 0) + 1 FROM {TABLE}
                    ON CONFLICT(singleton) DO UPDATE
                       SET revision = classification_revision.revision + 1
                    RETURNING revision"""
            ).fetchone()["revision"]
        stored = json.loads(encoded)
        self.connection.execute(
            f"""INSERT INTO {TABLE}(post_id,status,revision,document_json) VALUES(%s,%s,%s,%s::jsonb)
            ON CONFLICT(post_id) DO UPDATE SET status=excluded.status,revision=excluded.revision,document_json=excluded.document_json""",
            (post_id, stored["status"], self.revision, encoded),
        )


@contextmanager
def writer():
    source = _database_schema("resource_registry")
    with database().transaction() as c:
        lock(c, source)
        yield Writer(c)


def export_readonly():
    """Owner snapshot for inspection/backup, not an instruction to replay jobs."""
    with database().readonly_snapshot() as c:
        rows = [
            dict(r)
            for r in c.execute(
                f"SELECT post_id,status,revision,document_json FROM {TABLE} ORDER BY post_id"
            )
        ]
    return rows


def documents():
    with database().read_current() as connection:
        return Writer(connection).documents()


def snapshot():
    with database().readonly_snapshot() as c:
        r = c.execute(
            "SELECT revision FROM classification_revision WHERE singleton=1"
        ).fetchone()
        return (int(r["revision"]) if r else 0, Writer(c).documents())
