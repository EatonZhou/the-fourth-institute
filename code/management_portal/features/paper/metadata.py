"""PostgreSQL owner of Paper package metadata and derived catalog data."""
from contextlib import nullcontext
from pathlib import Path

from psycopg.types.json import Jsonb

from management_common.location_records import located_record, stored_record
from management_common.instance.locations import located_path
from .state_schema import database


def location(path):
    return stored_record({"path": str(Path(path).absolute())})["path"]


def table(name):
    return f'"{database().database.schema}".{name}'


def save_manifest(root, directory, manifest, *, connection=None, create=False):
    document = stored_record({**manifest, "root": str(directory)})
    args = (location(root), location(directory), manifest["paper_id"], Jsonb(document))
    target = table("manifests")
    with (nullcontext(connection) if connection is not None else database().transaction()) as db:
        if create:
            db.execute(f"INSERT INTO {target}(library,location,paper_id,document) VALUES (%s,%s,%s,%s)", args)
        else:
            row = db.execute(f"""UPDATE {target} SET document=%s
                WHERE library=%s AND location=%s AND paper_id=%s RETURNING paper_id""",
                (args[-1], *args[:3])).fetchone()
            if not row:
                raise KeyError(manifest["paper_id"])


def lookup(root, *, directory=None, identity=None):
    key, value = ("location", location(directory)) if directory is not None else ("paper_id", identity)
    with database().read() as db:
        row = db.execute(f"SELECT document FROM manifests WHERE library=%s AND {key}=%s",
                         (location(root), value)).fetchone()
    return located_record(row[0]) if row else {}


def directories(root):
    with database().read() as db:
        rows = db.execute("SELECT location,paper_id FROM manifests WHERE library=%s ORDER BY location",
                          (location(root),)).fetchall()
    return [(Path(located_path(row[0])), row[1]) for row in rows]


def matches(root, fingerprints):
    if not fingerprints:
        return []
    with database().read() as db:
        return db.execute("""SELECT paper_id, document->'fingerprints' FROM manifests
            WHERE library=%s AND document->'fingerprints' ?| %s::text[] ORDER BY location DESC""",
            (location(root), fingerprints)).fetchall()


def remove(root, directory, identity, connection):
    connection.execute(f"DELETE FROM {table('manifests')} WHERE library=%s AND location=%s AND paper_id=%s",
                       (location(root), location(directory), identity))
    keys = [location(directory), *(location(directory / name) for name in ("summary.md", "analysis.md", "exp.md"))]
    connection.execute(f"DELETE FROM {table('package_metadata')} WHERE location=ANY(%s)", (keys,))


def lock(kind, directory):
    key = str(directory) if kind == "ccf" else location(directory)
    return database().transaction("metadata:" + kind + ":" + key)


def read(kind, directory, default=None):
    with database().read() as db:
        row = db.execute("SELECT document FROM package_metadata WHERE kind=%s AND location=%s",
                         (kind, location(directory))).fetchone()
    return located_record(row[0]) if row else default


def write(kind, directory, value, *, connection=None):
    with (nullcontext(connection) if connection is not None else database().transaction()) as db:
        db.execute(f"""INSERT INTO {table('package_metadata')}(kind,location,document) VALUES (%s,%s,%s)
                       ON CONFLICT(kind,location) DO UPDATE SET document=excluded.document""",
                   (kind, location(directory), Jsonb(stored_record(value))))


def publish(root, directory, paper_id, connection):
    # Creation can resume after rename without rerunning the initializer.
    row = connection.execute(f"""DELETE FROM {table('package_metadata')}
        WHERE kind='preparation' AND location=%s AND document->>'paper_id'=%s RETURNING document""",
        (location(directory), paper_id)).fetchone()
    if not row:
        raise ValueError("Paper preparation is missing")
    save_manifest(root, directory, located_record(row[0]), connection=connection, create=True)


def cache_get(key, default, *, max_age=None):
    with database().read() as db:
        row = db.execute("""SELECT document FROM catalog_cache WHERE location=%s
            AND (%s::bigint IS NULL OR updated_at > now() - %s * interval '1 second')""",
            (str(key), max_age, max_age)).fetchone()
    return row[0] if row else default


def cache_put(key, value):
    with database().transaction() as db:
        db.execute("""INSERT INTO catalog_cache(location,document) VALUES (%s,%s)
            ON CONFLICT(location) DO UPDATE SET document=excluded.document, updated_at=now()""",
            (str(key), Jsonb(value)))


def prepare_adoption(directory, recovery_id, intent):
    """Commit the CAS intent before touching the file, even inside the job transaction."""
    from management_common.postgres.database import pooled_connection
    db = database().database
    with pooled_connection(db.dsn, schema=db.schema) as conn, conn.transaction():
        conn.execute("""INSERT INTO package_metadata(kind,location,document) VALUES (%s,%s,%s)""",
                     (recovery_id, location(directory), Jsonb(intent)))
