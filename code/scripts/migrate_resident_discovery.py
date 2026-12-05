"""Install catalog change triggers and retire discovery polling while SocietyService is stopped."""
import argparse
import json

from psycopg import sql

from management_common.portal.database import _database_schema, portal_database
from management_common.state import changes
from management_portal.society_service.resident_context.store import SCHEMA


def trigger_states(conn, society, sources):
    triggers = {}
    for source in sources:
        _, table = source.table.split(".")
        relation = sql.Identifier(society, table).as_string()
        row = conn.execute("""SELECT tgenabled FROM pg_trigger
            WHERE tgrelid=%s::regclass AND tgname=%s AND NOT tgisinternal""",
                           (relation, source.name)).fetchone()
        triggers[source.name] = row["tgenabled"] if row else None
    return triggers


def migrate(*, apply=False):
    db = portal_database(schema=SCHEMA)
    society = _database_schema("society")
    sources = [source for source in changes.STATE.stream_sources
               if source.stream in {"resident-catalog", "lineage-catalog"}]
    with db.transaction() if apply else db.readonly_snapshot() as conn:
        if apply:
            conn.execute("LOCK TABLE residents, work_summaries IN ACCESS EXCLUSIVE MODE")
        columns = {(row["table_name"], row["column_name"]) for row in conn.execute("""
            SELECT table_name, column_name FROM information_schema.columns WHERE table_schema=current_schema()
            AND (table_name,column_name) IN (('residents','last_checked_at'),('work_summaries','summary_json'))
        """)}
        old_summary = ("work_summaries", "summary_json") in columns
        legacy_data = (conn.execute("""SELECT count(*) AS n FROM work_summaries
            WHERE summary_json IS NOT NULL AND summary_json <> '{}'::jsonb""").fetchone()["n"]
                       if old_summary else 0)
        missing_layers = conn.execute("""SELECT count(*) AS n FROM work_summaries
            WHERE revision > 0 AND (layers IS NULL OR maintenance IS NULL)""").fetchone()["n"]
        missing_baselines = conn.execute("""SELECT count(*) AS n FROM residents
            WHERE generation > 0 AND coalesce(message_fingerprint,'')=''""").fetchone()["n"]
        triggers = trigger_states(conn, society, sources)

        result = {
            "apply": apply, "triggers_before": triggers, "last_checked_at": ("residents", "last_checked_at") in columns,
            "residents_checked": conn.execute("SELECT to_regclass(quote_ident(current_schema()) || '.residents_checked') IS NOT NULL AS present").fetchone()["present"],
            "summary_json": old_summary, "legacy_summary_rows": legacy_data,
            "missing_layer_rows": missing_layers, "missing_baseline_rows": missing_baselines,
        }
        result["ready"] = not (legacy_data or missing_layers or missing_baselines)
        if not apply:
            return result
        if not result["ready"]:
            raise ValueError(f"Discovery needs owner data maintenance before migration: {json.dumps(result)}")
        changes.install(conn)
        for source in sources:
            for statement in changes.source_ddl(society, source):
                conn.execute(statement)
        conn.execute(sql.SQL("DROP INDEX IF EXISTS {}").format(sql.Identifier(db.schema, "residents_checked")))
        conn.execute("ALTER TABLE residents DROP COLUMN IF EXISTS last_checked_at")
        if old_summary:
            conn.execute("ALTER TABLE work_summaries DROP COLUMN summary_json")
        states = trigger_states(conn, society, sources)
        if len(states) != len(sources) or any(value not in ("O", "A") for value in states.values()):
            raise RuntimeError("Discovery catalog change triggers are inactive")
        if conn.execute("""SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema()
                AND (table_name,column_name) IN (('residents','last_checked_at'),('work_summaries','summary_json')))
                OR to_regclass(quote_ident(current_schema()) || '.residents_checked') IS NOT NULL""").fetchone()[0]:
            raise RuntimeError("Obsolete Resident discovery polling state is still installed")
        return {**result, "triggers_after": states}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="apply the migration in one transaction")
    result = migrate(apply=parser.parse_args().apply)
    print(json.dumps(result))
    return 0 if result["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
