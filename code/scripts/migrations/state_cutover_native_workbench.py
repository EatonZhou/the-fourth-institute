"""Migrate installed workbenches after the common reading-state table upgrade."""
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from management_common.portal.database import _database_schema
from management_common.state import reads
from management_portal.workbench.reading_state import split


def migrate(conn):
    schema = _database_schema("workbenches")
    with conn.cursor(row_factory=tuple_row) as cur:
        if not cur.execute("SELECT to_regclass(%s)", (schema + ".page_packages",)).fetchone()[0]:
            verify(conn)
            return
        cur.execute(f"""ALTER TABLE {schema}.apps ADD COLUMN native_entrypoint TEXT UNIQUE;
            ALTER TABLE {schema}.versions ADD COLUMN manifest JSONB, ADD COLUMN panels JSONB,
                ADD COLUMN application JSONB, ADD COLUMN build JSONB,
                ADD COLUMN project_ids TEXT[] NOT NULL DEFAULT '{{}}';
            UPDATE {schema}.versions v SET manifest=p.manifest, panels=p.panels
              FROM {schema}.page_packages p WHERE (v.app_id,v.revision)=(p.app_id,p.revision);
            UPDATE {schema}.versions v SET application=p.application, build=p.build::jsonb
              FROM {schema}.application_packages p WHERE (v.app_id,v.revision)=(p.app_id,p.revision);
            UPDATE {schema}.versions v SET project_ids=p.ids FROM (
              SELECT app_id,revision,array_agg(project_id ORDER BY project_id) ids
              FROM {schema}.projects GROUP BY app_id,revision) p
              WHERE (v.app_id,v.revision)=(p.app_id,p.revision);
            UPDATE {schema}.apps a SET native_entrypoint=n.name
              FROM {schema}.native_entrypoints n WHERE a.id=n.app_id;""")
        if cur.execute(f"""SELECT 1 FROM {schema}.native_entrypoints n
                WHERE NOT EXISTS (SELECT FROM {schema}.apps a WHERE a.id=n.app_id
                  AND a.native_entrypoint=n.name)""").fetchone():
            raise ValueError("Unmapped native entrypoint")
        cur.execute(f"""DELETE FROM {schema}.versions v USING {schema}.apps a
            WHERE v.app_id=a.id AND v.revision NOT IN (a.revision,a.revision-1)
              AND v.revision IS DISTINCT FROM a.published;
            DROP TABLE {schema}.native_entrypoints, {schema}.page_packages,
                       {schema}.application_packages, {schema}.projects;
            LOCK TABLE {schema}.preferences IN SHARE ROW EXCLUSIVE MODE""")
        moved = set()
        for actor, app, document in cur.execute(
                f"SELECT actor,app_id,data FROM {schema}.preferences").fetchall():
            preferences, progress = split(document)
            if progress:
                identity = (reads.actor_key(actor), app)
                if identity in moved:
                    raise ValueError(f"Reading-state actor collision for workbench {app}")
                moved.add(identity)
                reads.merge_data(conn, actor, 'workbench:' + app, {'workbench': progress})
                cur.execute(f"UPDATE {schema}.preferences SET data=%s WHERE actor=%s AND app_id=%s",
                            (Jsonb(preferences), actor, app))


def verify(conn):
    schema = _database_schema("workbenches")
    with conn.cursor(row_factory=tuple_row) as cur:
        for name in ('native_entrypoints','page_packages','application_packages','projects'):
            if cur.execute("SELECT to_regclass(%s)", (schema + '.' + name,)).fetchone()[0]:
                raise ValueError(f"Legacy workbench relation {name} remains")
        if cur.execute(f"""SELECT 1 FROM {schema}.versions v JOIN {schema}.apps a ON a.id=v.app_id
            WHERE v.revision NOT IN (a.revision,a.revision-1) AND v.revision IS DISTINCT FROM a.published
               OR (v.application IS NULL) <> (v.build IS NULL)
               OR (v.manifest IS NULL) <> (v.panels IS NULL) LIMIT 1""").fetchone():
            raise ValueError("Unexpected retained workbench version or incomplete package")
        if cur.execute(f"""SELECT 1 FROM {schema}.apps a WHERE NOT EXISTS (
            SELECT FROM {schema}.versions v WHERE v.app_id=a.id AND v.revision=a.revision)
            OR (a.published IS NOT NULL AND NOT EXISTS (SELECT FROM {schema}.versions v
            WHERE v.app_id=a.id AND v.revision=a.published)) LIMIT 1""").fetchone():
            raise ValueError("Workbench current or published revision is missing")
        if any(split(doc)[1] for (doc,) in cur.execute(f"SELECT data FROM {schema}.preferences")):
            raise ValueError("Workbench reading data remains in preferences")
