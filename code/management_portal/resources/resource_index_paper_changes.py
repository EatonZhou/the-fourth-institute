"""Keyset bootstrap and committed changes to the Paper resource index."""
from __future__ import annotations

from management_common.location_records import located_record
from management_portal.resources.access import ResourceAccessPolicy

PAGE_SIZE = 128

DDL = """
CREATE TABLE IF NOT EXISTS paper_catalog_clock (
    singleton BOOLEAN PRIMARY KEY CHECK(singleton), revision BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_catalog_changes (
    resource_id TEXT PRIMARY KEY, revision BIGINT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS paper_catalog_delivered (
    actor TEXT NOT NULL, resource_id TEXT NOT NULL, PRIMARY KEY(actor,resource_id)
);
CREATE INDEX IF NOT EXISTS paper_catalog_bootstrap_key ON resource_index_records ((encode(sha256(resource_id::bytea),'hex')))
    WHERE left(resource_id,6)='paper_';
CREATE OR REPLACE FUNCTION track_indexed_paper() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
DECLARE target TEXT; tick BIGINT;
BEGIN
    IF TG_OP = 'DELETE' THEN target := OLD.resource_id; ELSE target := NEW.resource_id; END IF;
    INSERT INTO paper_catalog_clock VALUES(TRUE,1) ON CONFLICT(singleton) DO UPDATE
        SET revision=paper_catalog_clock.revision+1 RETURNING revision INTO tick;
    INSERT INTO paper_catalog_changes VALUES(target,tick) ON CONFLICT(resource_id)
        DO UPDATE SET revision=EXCLUDED.revision;
    RETURN NULL;
END $$;
CREATE OR REPLACE TRIGGER paper_catalog_insert AFTER INSERT ON resource_index_records
    FOR EACH ROW WHEN (left(NEW.resource_id,6)='paper_') EXECUTE FUNCTION track_indexed_paper();
CREATE OR REPLACE TRIGGER paper_catalog_delete AFTER DELETE ON resource_index_records
    FOR EACH ROW WHEN (left(OLD.resource_id,6)='paper_') EXECUTE FUNCTION track_indexed_paper();
CREATE OR REPLACE TRIGGER paper_catalog_update AFTER UPDATE ON resource_index_records
    FOR EACH ROW WHEN (left(NEW.resource_id,6)='paper_' AND (NEW.record_json - '_paper_keyword_text') IS DISTINCT FROM (OLD.record_json - '_paper_keyword_text'))
    EXECUTE FUNCTION track_indexed_paper();
"""


def page(store, actor, cursor):
    enabled = "paper" in store.resource_types.enabled_types()
    if cursor is not None and (not isinstance(cursor, dict) or type(cursor.get("revision")) is not int
                               or not 0 <= cursor["revision"] <= 2**63 - 1
                               or not isinstance(cursor.get("after", ""), str)):
        raise ValueError("Invalid Paper index cursor")
    from management_portal.permission_system import paper_catalog_access
    access = paper_catalog_access(actor, cursor.get("access") if cursor else None)
    reset = not cursor or cursor.get("enabled") != enabled or access["reset"]
    with store.database.connect() as connection:
        row = connection.execute("SELECT revision FROM paper_catalog_clock WHERE singleton").fetchone()
        head = row[0] if row else 0
        reset = reset or cursor["revision"] > head
        if reset:
            revision = head
            after = ""
        else:
            revision, after = cursor["revision"], cursor.get("after")
        ids = []
        more = False
        until = None
        if enabled and after is not None:
            rows = connection.execute(
                "SELECT resource_id,encode(sha256(resource_id::bytea),'hex') AS page_key "
                "FROM resource_index_records WHERE left(resource_id,6)='paper_' "
                "AND encode(sha256(resource_id::bytea),'hex')>%s ORDER BY page_key LIMIT %s", (after, PAGE_SIZE + 1),
            ).fetchall()
            ids = [r[0] for r in rows[:PAGE_SIZE]]
            more = len(rows) > PAGE_SIZE
            after = rows[PAGE_SIZE - 1]["page_key"] if more else None
            # Replay changes committed while earlier baseline pages were in flight.
            more = more or head > revision
        elif enabled:
            until = cursor.get("until", head)
            if type(until) is not int or not revision <= until <= head:
                raise ValueError("Invalid Paper change range")
            rows = connection.execute(
                "SELECT resource_id,revision FROM paper_catalog_changes WHERE revision>%s AND revision<=%s ORDER BY revision LIMIT %s",
                (revision, until, PAGE_SIZE + 1),
            ).fetchall()
            ids = [r[0] for r in rows[:PAGE_SIZE]]
            if ids:
                revision = rows[len(ids)-1]["revision"]
            more = len(rows) > PAGE_SIZE
            if not more:
                revision, until = until, None
        if enabled:
            ids = list(dict.fromkeys([*ids, *(rid for rid in access["ids"] if rid.startswith("paper_"))]))
        next_cursor = {"revision": revision, "access": access["cursor"], "enabled": enabled}
        if until is not None:
            next_cursor["until"] = until
        if after is not None:
            next_cursor["after"] = after
        result = {"cursor": next_cursor, "upserts": [], "removed": [], "reset": bool(reset),
                  "more": more or access["more"]}
        if ids:
            visible = ResourceAccessPolicy().readable_ids(ids, actor=actor)
            records = connection.execute(
                "SELECT resource_id,record_json - '_paper_keyword_text' AS record_json "
                "FROM resource_index_records WHERE resource_id=ANY(%s)",
                (list(visible),),
            ).fetchall() if visible else []
            result["upserts"] = [located_record(row["record_json"]) for row in records]
            delivered = {row["resource_id"] for row in records}
            if delivered:
                connection.execute("INSERT INTO paper_catalog_delivered SELECT %s,unnest(%s::text[]) "
                                   "ON CONFLICT DO NOTHING", (actor, sorted(delivered)))
            missing = set(ids) - delivered
            # A removal may disclose only IDs previously delivered to this actor.
            if missing:
                result["removed"] = [r[0] for r in connection.execute(
                    "SELECT resource_id FROM paper_catalog_delivered WHERE actor=%s AND resource_id=ANY(%s)",
                    (actor, list(missing)),
                )]
        return result
