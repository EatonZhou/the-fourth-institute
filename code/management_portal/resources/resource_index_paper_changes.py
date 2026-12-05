"""Keyset bootstrap and committed changes to the Paper resource index."""
from __future__ import annotations

from hashlib import sha256
from management_common.state import changes
from management_common.location_records import located_record
from management_portal.resources.access import ResourceAccessPolicy

PAGE_SIZE = 128

def install(connection):
    changes.install(connection)
    namespace = changes.schema()
    connection.execute(f"""
CREATE INDEX IF NOT EXISTS paper_catalog_bootstrap_key ON resource_index_records ((encode(sha256(resource_id::bytea),'hex')))
    WHERE left(resource_id,6)='paper_';
CREATE OR REPLACE FUNCTION track_indexed_paper() RETURNS trigger LANGUAGE plpgsql
SET search_path FROM CURRENT AS $$
BEGIN
    IF TG_OP='DELETE' THEN
        PERFORM "{namespace}".record('paper-catalog','',OLD.resource_id,false);
    ELSE
        PERFORM "{namespace}".record('paper-catalog','',NEW.resource_id,true);
    END IF;
    RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS paper_catalog_insert ON resource_index_records;
CREATE CONSTRAINT TRIGGER paper_catalog_insert AFTER INSERT ON resource_index_records DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW WHEN (left(NEW.resource_id,6)='paper_') EXECUTE FUNCTION track_indexed_paper();
DROP TRIGGER IF EXISTS paper_catalog_delete ON resource_index_records;
CREATE CONSTRAINT TRIGGER paper_catalog_delete AFTER DELETE ON resource_index_records DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW WHEN (left(OLD.resource_id,6)='paper_') EXECUTE FUNCTION track_indexed_paper();
DROP TRIGGER IF EXISTS paper_catalog_update ON resource_index_records;
CREATE CONSTRAINT TRIGGER paper_catalog_update AFTER UPDATE ON resource_index_records DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW WHEN (left(NEW.resource_id,6)='paper_' AND (NEW.record_json - '_paper_keyword_text') IS DISTINCT FROM (OLD.record_json - '_paper_keyword_text'))
    EXECUTE FUNCTION track_indexed_paper();
""")


def page(store, actor, cursor):
    enabled = "paper" in store.resource_types.enabled_types()
    if cursor is not None and (not isinstance(cursor, dict) or type(cursor.get("revision")) is not int
                               or not 0 <= cursor["revision"] <= 2**63 - 1
                               or not isinstance(cursor.get("after", ""), str)):
        raise ValueError("Invalid Paper index cursor")
    from management_portal.permission_system import paper_catalog_access
    access = paper_catalog_access(actor, cursor.get("access") if cursor else None)
    reset = not cursor or cursor.get("enabled") != enabled or access["reset"]
    with store.database.snapshot() as connection:
        feed = changes.page(connection, "paper-catalog", after=(cursor or {}).get("revision"), limit=PAGE_SIZE)
        head = feed.head
        reset = reset or feed.reset
        if reset:
            revision = head
            after = ""
        else:
            revision, after = cursor["revision"], cursor.get("after")
        ids = []
        more = False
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
            ids = [key for key, _, _ in feed.items]
            revision = feed.cursor
            more = revision < head
        if enabled:
            ids = list(dict.fromkeys([*ids, *(rid for rid in access["ids"] if rid.startswith("paper_"))]))
        next_cursor = {"revision": revision, "access": access["cursor"], "enabled": enabled}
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
            if not reset:
                result["removed"] = [sha256(key.encode()).hexdigest() for key in sorted(set(ids) - delivered)]
            for row in result["upserts"]:
                row["catalog_key"] = sha256(row["resource_id"].encode()).hexdigest()
        return result
