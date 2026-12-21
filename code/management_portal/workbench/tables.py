"""Workbench identity, versioned page definitions and business relationships.

``apps.actor`` is the workbench's creator; who may change a workbench is the
permission system's answer, not a stored list."""
from __future__ import annotations
from management_common.database.identifiers import quote_identifier
from management_common.portal.database import _database_schema
from management_common.tasks.kinds import TaskKind
from datetime import timedelta
from psycopg.types.json import Jsonb
from management_common.database.time import instant, iso_time, decode_times

from management_common.state.registry import ObjectKind, Reading, StateDeclaration, Table

from .derived_rows import RULES
from .errors import ProjectionError

def rename_project(connection, old_id, new_id, *, apply):
    """Only live and published revisions are current Project references."""
    namespace = _database_schema("workbenches")
    schema = quote_identifier(namespace)
    versions = f"{schema}.versions"
    if not connection.execute("SELECT to_regclass(%s)", (versions,)).fetchone()[0]:
        return {}
    live = "v.app_id=a.id AND v.revision IN (a.revision,a.published) AND %s=ANY(v.project_ids)"
    if apply:
        # Take the same lock as Workbench deletion and lock matching apps before
        # resolving their current and published revisions for the update.
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (namespace,))
        connection.execute(f"""SELECT a.id FROM {schema}.apps a
            WHERE EXISTS (SELECT 1 FROM {versions} v WHERE {live})
            ORDER BY a.id FOR UPDATE""", (old_id,)).fetchall()
        # Workbench stores a sorted set of IDs on each version.
        count = connection.execute(f"""UPDATE {versions} v SET project_ids=ARRAY(
            SELECT DISTINCT id COLLATE "C" FROM unnest(array_replace(v.project_ids,%s,%s)) AS ids(id)
            ORDER BY 1)
            FROM {schema}.apps a WHERE {live}""", (old_id, new_id, old_id)).rowcount
    else:
        count = connection.execute(f"SELECT count(*) FROM {schema}.apps a JOIN {versions} v ON {live}",
                                   (old_id,)).fetchone()[0]
    return {"workbenches.versions": count} if count else {}


STATE = StateDeclaration(
    references=RULES,
    owner="workbench",
    tables=(
        Table("workbenches.apps", "business", "keep"),
        Table("workbenches.versions", "business", "keep"),
        Table("workbenches.bindings", "business", "keep"),
        Table("workbenches.binding_targets", "business", "keep"),
        Table("workbenches.preferences", "business", "clear"),
        Table("workbenches.role_requests", "business", "clear"),
        Table("workbenches.generations", "history", "clear"),
    ),
    objects=(ObjectKind("workbench", "workbenches.apps",
                        cascade=("workbenches.versions",),
                        explicit_delete=("workbenches.preferences", "workbenches.role_requests")),),
    reads=(Reading("workbench:", "SDK progress and seen item keys"),),
    tasks={
        "workbench.generation": TaskKind("Web", timedelta(hours=24)),
        "workbench.projection_release": TaskKind("Web", timedelta(hours=168)),
    },
)


DDL = """
CREATE TABLE IF NOT EXISTS apps (
 id TEXT PRIMARY KEY, actor TEXT NOT NULL, builtin TEXT NOT NULL,
 revision BIGINT NOT NULL, published BIGINT, created_at TIMESTAMPTZ NOT NULL,
 updated_at TIMESTAMPTZ NOT NULL, navigation TEXT NOT NULL,
 native_entrypoint TEXT UNIQUE,
 UNIQUE(actor,builtin)
);
CREATE TABLE IF NOT EXISTS versions (
 app_id TEXT NOT NULL REFERENCES apps(id) ON DELETE CASCADE,
 revision INTEGER NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL,
 html TEXT NOT NULL, path TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL,
 manifest JSONB, panels JSONB, application JSONB, build JSONB,
 project_ids TEXT[] NOT NULL DEFAULT '{}',
 PRIMARY KEY(app_id,revision)
);
CREATE TABLE IF NOT EXISTS bindings (
 app_id TEXT NOT NULL, revision INTEGER NOT NULL, alias TEXT NOT NULL,
 lineage_id TEXT NOT NULL, PRIMARY KEY(app_id,revision,alias),
 FOREIGN KEY(app_id,revision) REFERENCES versions ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS binding_targets (
 app_id TEXT NOT NULL, revision INTEGER NOT NULL, alias TEXT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('residents','events')), name TEXT NOT NULL,
 target_id TEXT NOT NULL, PRIMARY KEY(app_id,revision,alias,kind,name),
 FOREIGN KEY(app_id,revision,alias) REFERENCES bindings ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS binding_targets_resident_idx
 ON binding_targets(target_id,app_id,revision,alias) INCLUDE(name) WHERE kind='residents';
"""


def save_version(connection, app_id, revision, value):
    from .application_retention import reconcile
    from management_common.directory.retention import RetentionStore
    retention = RetentionStore()
    retention.queue.lock(connection)
    allowed = {'workbench_id','builtin','title','description','html','path','updated_at',
               'created_at','created_by','project_ids','navigation','bindings','manifest','panels',
               'application','application_build'}
    if set(value) - allowed:
        raise ValueError('Unknown workbench definition fields: ' + ','.join(sorted(set(value) - allowed)))
    connection.execute(
        """INSERT INTO versions(app_id,revision,title,description,html,path,updated_at,
               manifest,panels,application,build,project_ids)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (app_id, revision, *(value.get(k, '') for k in ('title','description','html','path')),
         instant(value['updated_at']), *(Jsonb(value[k]) if value.get(k) is not None else None
                                        for k in ('manifest','panels','application','application_build')),
         sorted(set(value.get('project_ids', [])))))
    for alias, binding in value.get('bindings', {}).items():
        if set(binding) - {'lineage_id','residents','events'}:
            raise ValueError('Unknown workbench binding fields')
        connection.execute('INSERT INTO bindings VALUES (%s,%s,%s,%s)', (app_id,revision,alias,binding['lineage_id']))
        for kind in ('residents','events'):
            for name, target in binding.get(kind, {}).items():
                connection.execute('INSERT INTO binding_targets VALUES (%s,%s,%s,%s,%s,%s)', (app_id,revision,alias,kind,name,target))
    prune_versions(connection, app_id)
    reconcile(connection)


def prune_versions(connection, app_id):
    connection.execute("""DELETE FROM versions v USING apps a
        WHERE a.id=%s AND v.app_id=a.id AND v.revision NOT IN (a.revision,a.revision-1)
          AND v.revision IS DISTINCT FROM a.published""", (app_id,))


def version_projects(connection, app_id, revision):
    return connection.execute(
        "SELECT project_ids FROM versions WHERE app_id=%s AND revision=%s",
        (app_id, revision)).fetchone()[0]


def manifest(connection, row, revision=None):
    app_id = row['id']
    revision = row['revision'] if revision is None else revision
    page = connection.execute('SELECT title,description,html,path,updated_at,manifest,panels,application,build,project_ids FROM versions WHERE app_id=%s AND revision=%s', (app_id,revision)).fetchone()
    if page is None:
        raise ProjectionError('projection.revision', '工作台修订不存在', 404)
    bindings = {r['alias']: {'lineage_id': r['lineage_id'], 'residents': {}, 'events': {}}
                for r in connection.execute('SELECT alias,lineage_id FROM bindings WHERE app_id=%s AND revision=%s ORDER BY alias', (app_id,revision))}
    for target in connection.execute('SELECT alias,kind,name,target_id FROM binding_targets WHERE app_id=%s AND revision=%s', (app_id,revision)):
        bindings[target['alias']][target['kind']][target['name']] = target['target_id']
    return _definition(row, page, bindings)


def directory_manifests(connection, rows, *, catalog):
    """Read just the authorized versions and their bindings in one snapshot."""
    # Project membership and visibility use the latest revision. Catalog cards
    # display the published revision when available, without its page sources.
    ids = [row['id'] for row in rows]
    revisions = [row['published'] if catalog and row['published'] else row['revision'] for row in rows]
    sources = '' if catalog else ', v.html, v.panels'
    pages = connection.execute(f"""
        WITH selected AS (
            SELECT * FROM unnest(%s::text[], %s::integer[]) AS s(app_id, revision)
        ), links AS (
            SELECT app_id, revision,
                   array_agg(ARRAY[b.alias, b.lineage_id, t.kind, t.name, t.target_id] ORDER BY b.alias) AS assignments
            FROM selected JOIN bindings b USING (app_id, revision)
            LEFT JOIN binding_targets t USING (app_id, revision, alias)
            GROUP BY app_id, revision
        )
        SELECT v.app_id, v.title, v.description, v.path, v.updated_at, v.manifest,
               v.application, v.build, v.project_ids, links.assignments {sources}
        FROM selected JOIN versions v USING (app_id, revision)
        LEFT JOIN links USING (app_id, revision)
    """, (ids, revisions))
    by_id = {page['app_id']: dict(page) for page in pages}
    result = []
    for row in rows:
        page = by_id.get(row['id'])
        if page is None:
            raise ProjectionError('projection.revision', '工作台修订不存在', 404)
        del page['app_id']
        bindings = {}
        for alias, lineage_id, kind, name, target_id in page.pop('assignments') or ():
            if alias not in bindings:
                bindings[alias] = {'lineage_id': lineage_id, 'residents': {}, 'events': {}}
            if kind:
                bindings[alias][kind][name] = target_id
        app = _definition(row, page, bindings)
        app.update(revision=row['revision'], published_revision=row['published'])
        result.append(app)
    return result


def _definition(row, page, bindings):
    app_id = row['id']
    definition = decode_times(page, ('updated_at',))
    build = definition.pop('build')
    if definition['manifest'] is None:
        del definition['manifest']
        definition.pop('panels', None)
    if definition['application'] is None:
        del definition['application']
    else:
        definition['application_build'] = build
    return {**definition,
            'workbench_id': app_id, 'builtin': '' if row['builtin'] == app_id else row['builtin'],
            'created_at': iso_time(row['created_at']), 'created_by': row['actor'], 'navigation': row['navigation'],
            'bindings': bindings}
