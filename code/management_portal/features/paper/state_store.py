"""Paper content and tasks with explicit fields and no count-based retention.

Chronology uses created_at with a stable ID tie-breaker. JSON is reserved for
named generated results, usage, process ownership and input receipts.
"""
from __future__ import annotations
from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration
from contextlib import ExitStack, contextmanager
from functools import lru_cache
from psycopg.types.json import Jsonb
from management_common.database.time import epoch_seconds, instant
from management_common.domain_database import DomainDatabase
from management_common.location_records import located_record, stored_record

from . import job_records as jobs

SCHEMA = "paper"
OWNER = "state"
CONTENT = {"paper_id": "TEXT", "created_by": "TEXT", "created_at": "TIMESTAMPTZ"}
TASK = {
    "status": "TEXT", "step": "TEXT", "created_by": "TEXT",
    "created_at": "TIMESTAMPTZ", "updated_at": "TIMESTAMPTZ", "error": "TEXT",
}
PAPER_TASK = {**TASK, "paper_id": "TEXT", "paper_title": "TEXT"}
ANALYSIS_TASK = {**PAPER_TASK, "progress": "INTEGER", "usage": "JSONB"}
KINDS = {
    "review_jobs": ("job_id", {
        **PAPER_TASK, "review_id": "TEXT", "title": "TEXT", "process_owner": "JSONB",
    }),
    "reviews": ("review_id", {
        **CONTENT, "title": "TEXT", "status": "TEXT", "source": "TEXT",
        "summary": "TEXT", "overall_recommendation": "TEXT", "confidence": "TEXT",
        "author_action_memo": "TEXT", "raw_response": "TEXT", "error": "TEXT",
        "reviewers": "JSONB", "library_check": "JSONB", "usage": "JSONB",
    }),
    "notes": ("note_id", {**CONTENT, "body": "TEXT"}),
    "deep_read_jobs": ("job_id", {
        **ANALYSIS_TASK, "analysis_path": "TEXT", "resident_id": "TEXT",
        "resident_input_message_id": "TEXT", "resident_reply_message_ids": "TEXT[]",
        "resident_usage_message_id": "TEXT", "resident_handoff": "JSONB", "lineage_id": "TEXT",
    }),
    "exp_jobs": ("job_id", {**ANALYSIS_TASK, "exp_path": "TEXT"}),
    "collector_jobs": ("job_id", {
        **TASK, "direction": "TEXT", "collector_contract": "TEXT",
        "requested_message_id": "TEXT", "process_owner": "JSONB",
        "max_papers": "INTEGER", "progress": "INTEGER", "registered_count": "INTEGER",
        "existing_paper_ids": "TEXT[]", "deleted": "BOOLEAN",
        "summary": "TEXT", "result_path": "TEXT", "stdout_path": "TEXT", "stderr_path": "TEXT",
        "results": "JSONB", "invocation": "JSONB", "usage": "JSONB",
    }),
}


def _record_table(kind):
    identity, fields = KINDS[kind]
    if kind == "review_jobs":
        return ""
    if kind in jobs.KINDS:
        fields = {k: v for k, v in fields.items() if k not in jobs.LIFECYCLE}
    columns = ",".join(f"{key} {sql_type}" for key, sql_type in fields.items())
    ddl = f"CREATE TABLE IF NOT EXISTS {kind} ({identity} TEXT PRIMARY KEY,{columns});\n"
    if "paper_id" in fields:
        index_columns = "paper_id,created_at" if "created_at" in fields else "paper_id"
        ddl += f"CREATE INDEX IF NOT EXISTS {kind}_paper ON {kind}({index_columns},{identity});\n"
    return ddl


DDL = "".join(_record_table(kind) for kind in KINDS) + """

CREATE TABLE IF NOT EXISTS curated_venues (
    dblp_conf_key TEXT PRIMARY KEY,
    position BIGSERIAL NOT NULL,
    venue JSONB NOT NULL CHECK (venue->>'dblp_conf_key' = dblp_conf_key)
);
CREATE TABLE IF NOT EXISTS review_catalog_clock (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK(singleton), revision BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS review_catalog_changes (
    paper_id TEXT PRIMARY KEY, revision BIGINT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS review_projection_clock (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK(singleton), revision BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS review_projection_changes (
    review_id TEXT PRIMARY KEY, revision BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS review_projection_revision ON review_projection_changes(revision);
CREATE OR REPLACE FUNCTION track_review_projection() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
DECLARE tick BIGINT;
BEGIN
    INSERT INTO review_projection_clock VALUES(TRUE,1) ON CONFLICT(singleton)
        DO UPDATE SET revision=review_projection_clock.revision+1 RETURNING revision INTO tick;
    INSERT INTO review_projection_changes(review_id,revision)
        SELECT DISTINCT id,tick FROM unnest(ARRAY[
            CASE WHEN TG_OP <> 'INSERT' THEN OLD.review_id END,
            CASE WHEN TG_OP <> 'DELETE' THEN NEW.review_id END]) AS t(id) WHERE id IS NOT NULL
        ON CONFLICT(review_id) DO UPDATE SET revision=EXCLUDED.revision;
    RETURN NULL;
END $$;
CREATE OR REPLACE TRIGGER track_review_projection AFTER INSERT OR UPDATE OR DELETE ON reviews
    FOR EACH ROW EXECUTE FUNCTION track_review_projection();
CREATE OR REPLACE FUNCTION track_catalog_review() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
DECLARE target TEXT; tick BIGINT;
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.paper_id IS NOT DISTINCT FROM OLD.paper_id THEN RETURN NULL; END IF;
    FOR target IN SELECT DISTINCT id FROM unnest(ARRAY[
        CASE WHEN TG_OP <> 'INSERT' THEN OLD.paper_id END,
        CASE WHEN TG_OP <> 'DELETE' THEN NEW.paper_id END]) AS t(id) WHERE id IS NOT NULL
    LOOP
        INSERT INTO review_catalog_clock VALUES(TRUE,1) ON CONFLICT(singleton)
            DO UPDATE SET revision=review_catalog_clock.revision+1 RETURNING revision INTO tick;
        INSERT INTO review_catalog_changes VALUES(target,tick) ON CONFLICT(paper_id)
            DO UPDATE SET revision=EXCLUDED.revision;
    END LOOP;
    RETURN NULL;
END $$;
CREATE OR REPLACE TRIGGER track_catalog_review AFTER INSERT OR UPDATE OF paper_id OR DELETE ON reviews
    FOR EACH ROW EXECUTE FUNCTION track_catalog_review();
"""


@lru_cache(maxsize=8)
def _database(dsn, namespace):
    return DomainDatabase(SCHEMA, OWNER, DDL)


def database():
    return _database(portal_database_url(), configuration().database_namespace)


def install():
    """Install current owner tables explicitly before serving requests."""
    database().install()


def _kind(kind):
    if kind not in KINDS:
        raise ValueError(f"unknown Paper record kind: {kind}")
    return KINDS[kind]


def lock_key(kind):
    """Compound decisions exclude writers; single-row mutations can share the key."""
    _kind(kind)
    return "records:" + kind


@contextmanager
def locked_item(kind, scope, identity):
    """Bulk operations exclude mutations, while unrelated jobs proceed together."""
    key = lock_key(kind)
    db = database()
    with db.transaction(key, shared=True):
        with db.transaction(f"{key}:{scope}:{identity}") as connection:
            yield connection


def mutation_lock(kind, identity):
    if kind in {"deep_read_jobs", "exp_jobs", "review_jobs"}:
        return locked_item(kind, "job", identity)
    return database().transaction(lock_key(kind), shared=True)


@contextmanager
def locked(*kinds):
    for kind in kinds:
        _kind(kind)
    with ExitStack() as stack:
        connection = None
        for kind in KINDS:
            if kind in kinds:
                connection = stack.enter_context(database().transaction(lock_key(kind)))
        if connection is None:
            connection = stack.enter_context(database().transaction())
        yield connection


def decode(kind, row, *, reviews=None):
    """The Paper wire contract uses epoch seconds; SQL uses TIMESTAMPTZ."""
    identity, fields = _kind(kind)
    record = {key: epoch_seconds(value) if fields.get(key) == "TIMESTAMPTZ" else value
              for key, value in dict(row).items() if value is not None and (key in fields or key == identity)}
    if kind == "review_jobs" and record.get("review_id"):
        review_id = record["review_id"]
        record["result"] = (get("reviews", review_id) if reviews is None else reviews.get(review_id)) or {}
    return located_record(record)


def decode_many(connection, kind, rows):
    reviews = {}
    if kind == "review_jobs":
        review_ids = {row["review_id"] for row in rows if row["review_id"]}
        if review_ids:
            reviews = {
                review["review_id"]: decode("reviews", review)
                for review in connection.execute("SELECT * FROM reviews WHERE review_id=ANY(%s)",
                                                 (sorted(review_ids),))
            }
    return [decode(kind, row, reviews=reviews) for row in rows]


def encode(kind, record):
    record = stored_record(record)
    identity, fields = _kind(kind)
    unknown = set(record) - {identity, *fields}
    if unknown:
        raise ValueError(f"Unknown Paper {kind} fields: {sorted(unknown)}")
    if not str(record.get(identity) or "").strip():
        raise ValueError("Paper record ID required")
    return {key: Jsonb(value) if fields.get(key) == "JSONB" else
            instant(value) if fields.get(key) == "TIMESTAMPTZ" else value
            for key, value in record.items()}


def records(kind, *, paper_id=None):
    identity, fields = _kind(kind)
    if paper_id is not None and "paper_id" not in fields:
        raise ValueError(f"Paper record kind has no paper: {kind}")
    where = " WHERE paper_id=%s" if paper_id is not None else ""
    with database().read() as connection:
        rows = connection.execute(
            f"SELECT * FROM {jobs.relation(kind)}{where} ORDER BY created_at NULLS FIRST,{identity}",
            (str(paper_id),) if paper_id is not None else (),
        ).fetchall()
        return decode_many(connection, kind, rows)


def get(kind, record_id):
    identity, _fields = _kind(kind)
    if not record_id:
        return None
    with database().read() as connection:
        row = connection.execute(f"SELECT * FROM {jobs.relation(kind)} WHERE {identity}=%s", (str(record_id),)).fetchone()
        return decode(kind, row) if row else None


def latest(kind, *, paper_id):
    """Select one record without materializing the Paper's complete history."""
    identity, fields = _kind(kind)
    if "paper_id" not in fields:
        raise ValueError(f"Paper record kind has no paper: {kind}")
    with database().read() as connection:
        row = connection.execute(
            f"SELECT * FROM {jobs.relation(kind)} WHERE paper_id=%s "
            f"ORDER BY created_at DESC NULLS LAST,{identity} DESC LIMIT 1", (str(paper_id),),
        ).fetchone()
        return decode(kind, row) if row else None


def latest_per_paper(kind, *, paper_ids):
    """Return one latest record per authorized Paper, before any status filter."""
    identity, fields = _kind(kind)
    if "paper_id" not in fields:
        raise ValueError(f"Paper record kind has no paper: {kind}")
    ids = sorted({str(paper_id) for paper_id in paper_ids})
    if not ids:
        return []
    with database().read() as connection:
        rows = connection.execute(
            f"SELECT DISTINCT ON (paper_id) * FROM {jobs.relation(kind)} WHERE paper_id=ANY(%s) "
            f"ORDER BY paper_id,created_at DESC NULLS LAST,{identity} DESC", (ids,),
        ).fetchall()
        return decode_many(connection, kind, rows)


def count_for_papers(kind, *, paper_ids):
    """Aggregate within the caller's selected Paper set without loading bodies."""
    _identity, fields = _kind(kind)
    if "paper_id" not in fields:
        raise ValueError(f"Paper record kind has no paper: {kind}")
    ids = sorted({str(paper_id) for paper_id in paper_ids})
    if not ids:
        return 0
    with database().read() as connection:
        row = connection.execute(
            f"SELECT count(*) AS count FROM {jobs.relation(kind)} WHERE paper_id=ANY(%s)", (ids,),
        ).fetchone()
        return int(row["count"])


def review_projection_changes(after, *, include_existing=False):
    """Read committed IDs and their upper watermark in one database snapshot."""
    with database().read() as connection:
        if after is None:
            row = connection.execute("SELECT revision FROM review_projection_clock WHERE singleton").fetchone()
            revision = int(row["revision"]) if row else 0
            # Sample the clock first. Changes concurrent with enumeration
            # can be replayed from that watermark.
            ids = ([item["review_id"] for item in connection.execute("SELECT review_id FROM reviews").fetchall()]
                   if include_existing else [])
            return revision, ids
        rows = connection.execute(
            "SELECT review_id,revision FROM review_projection_changes WHERE revision>%s ORDER BY revision,review_id",
            (after,),
        ).fetchall()
    return (int(rows[-1]["revision"]) if rows else after), [row["review_id"] for row in rows]


def catalog_review_changes(after, limit):
    with database().read() as connection:
        if after is None:
            clock = connection.execute("SELECT revision FROM review_catalog_clock WHERE singleton").fetchone()
            return (clock[0] if clock else 0), [], False
        rows = connection.execute(
            "SELECT paper_id,revision FROM review_catalog_changes WHERE revision>%s ORDER BY revision LIMIT %s",
            (after, limit + 1),
        ).fetchall()
    page = rows[:limit]
    return (page[-1]["revision"] if page else after), [row["paper_id"] for row in page], len(rows) > limit


def catalog_review_counts(paper_ids):
    if not paper_ids:
        return {}
    with database().read() as connection:
        rows = connection.execute(
            "SELECT paper_id,count(*) AS count FROM reviews WHERE paper_id=ANY(%s) GROUP BY paper_id",
            (list(paper_ids),),
        ).fetchall()
    return {row["paper_id"]: row["count"] for row in rows}


def _write_job(connection, kind, record, *, create):
    identity = record["job_id"]
    from management_common.tasks.attempts import current_attempt
    attempt = current_attempt()
    owned = attempt and (attempt["kind"], attempt["task_id"]) == ("paper-" + jobs.KINDS[kind], identity)
    if owned:
        jobs.lock_attempt(connection, attempt)
    current = get(kind, identity)
    if create and current:
        from psycopg.errors import UniqueViolation
        raise UniqueViolation("Paper job ID already exists")
    if not current and not jobs.admit(connection, kind, record):
        raise ValueError("Paper job ID has already been used")
    if current:
        for key in ("created_by", "paper_id"):
            if key in record and record[key] != current.get(key):
                raise ValueError(f"Paper job {key} belongs to its original admission")
        if owned and set(record) <= {"job_id","status","step","progress","error","updated_at"} and (
                record.get("status", "running") == "running" and record.get("error", current["error"]) == current["error"]):
            from management_common.tasks.store import update_progress
            progress = {dest: record.get(src, current.get(src)) for src, dest in
                        (("step","step"), ("progress","percent")) if src in record or src in current}
            update_progress(connection, attempt, progress, force=progress.get("step") != current.get("step"))
            return get(kind, identity)
    values = encode(kind, record)
    if kind != "review_jobs":
        values = {k: v for k, v in values.items() if k not in jobs.LIFECYCLE}
        changes = [k for k in values if k != "job_id"]
        action = "DO UPDATE SET " + ",".join(f"{k}=excluded.{k}" for k in changes) if changes else "DO NOTHING"
        if changes or not current:
            connection.execute(f"INSERT INTO {kind} ({','.join(values)}) VALUES ({','.join(['%s'] * len(values))}) "
                               f"ON CONFLICT (job_id) {action}", tuple(values.values()))
    jobs.change(connection, jobs.KINDS[kind], identity, record)
    return get(kind, identity)


def append(kind, record):
    values = encode(kind, record)
    identity, _fields = _kind(kind)
    with mutation_lock(kind, record[identity]) as connection:
        if kind in jobs.KINDS:
            return _write_job(connection, kind, record, create=True)
        row = connection.execute(
            f"INSERT INTO {kind} ({','.join(values)}) VALUES ({','.join(['%s'] * len(values))}) RETURNING *",
            tuple(values.values()),
        ).fetchone()
        return decode(kind, row)


def merge(kind, record_id, patch):
    identity, _fields = _kind(kind)
    values = encode(kind, {**patch, identity: record_id})
    changes = [key for key in values if key != identity]
    update = ",".join(f"{key}=excluded.{key}" for key in changes) or f"{identity}=excluded.{identity}"
    with mutation_lock(kind, record_id) as connection:
        if kind in jobs.KINDS:
            return _write_job(connection, kind, {**patch, identity: record_id}, create=False)
        row = connection.execute(
            f"INSERT INTO {kind} ({','.join(values)}) VALUES ({','.join(['%s'] * len(values))}) "
            f"ON CONFLICT ({identity}) DO UPDATE SET {update} RETURNING *", tuple(values.values()),
        ).fetchone()
        return decode(kind, row)


def delete(kind, record_id):
    identity, _fields = _kind(kind)
    with mutation_lock(kind, record_id) as connection:
        if kind in jobs.KINDS:
            job = get(kind, record_id)
            if not job:
                return None
            if job["status"] in {"running", "queued"}:
                jobs.change(connection, jobs.KINDS[kind], str(record_id),
                            {"status": "cancelled", "error": "Paper job removed"})
            if kind == "review_jobs":
                connection.execute(f"UPDATE {jobs.tasks()} SET result_ref=result_ref || %s WHERE kind='paper-review' AND task_id=%s",
                                   (Jsonb({"removed": True}), record_id))
            else:
                connection.execute(f"DELETE FROM {kind} WHERE job_id=%s", (record_id,))
            return job
        row = connection.execute(f"DELETE FROM {kind} WHERE {identity}=%s RETURNING *", (str(record_id),)).fetchone()
        return decode(kind, row) if row else None


def delete_paper(kind, paper_id):
    if "paper_id" not in _kind(kind)[1]:
        raise ValueError(f"Paper record kind has no paper: {kind}")
    with database().transaction(lock_key(kind)) as connection:
        if kind in jobs.KINDS:
            rows = connection.execute(
                f"SELECT job_id FROM {jobs.relation(kind)} WHERE paper_id=%s ORDER BY job_id", (paper_id,)
            ).fetchall()
            for row in rows:
                delete(kind, row["job_id"])
            return len(rows)
        return connection.execute(f"DELETE FROM {kind} WHERE paper_id=%s", (str(paper_id),)).rowcount


def curated_venues():
    with database().read() as connection:
        return [row[0] for row in connection.execute("SELECT venue FROM curated_venues ORDER BY position")]


def admit_deep_read(record):
    """One active shared analysis per paper, serialized across Web processes.

    Concurrent admissions for the same paper share an exclusive lock.
    This is a registration transaction: no catalog, files, PDF or model IO.
    """
    with locked_item("deep_read_jobs", "paper", record["paper_id"]) as connection:
        row = connection.execute(
            f"SELECT * FROM {jobs.relation('deep_read_jobs')} WHERE paper_id=%s AND status IN ('queued','running') "
            "ORDER BY created_at DESC,job_id DESC LIMIT 1", (record['paper_id'],)).fetchone()
        if row:
            return decode("deep_read_jobs", row), False
        return _write_job(connection, "deep_read_jobs", record, create=True), True


def collection_job(job_id: str) -> dict | None:
    return get("collector_jobs", str(job_id or "").strip())
