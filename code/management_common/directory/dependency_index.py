"""Read directory index candidates without running mutation hooks."""
from ..portal.database import _database_schema
from ..instance.manifest import current_instance
from .paths import cleanup_location, cleanup_path, lexical_path


def schema():
    return '"' + _database_schema('directory_lifecycle') + '"'


def installed(connection):
    return connection.execute('SELECT to_regclass(%s)',
        (schema() + '.directory_dependencies',)).fetchone()[0] is not None


def available(connection):
    if not installed(connection):
        return False
    row = connection.execute(f'SELECT ready FROM {schema()}.directory_dependency_state WHERE singleton').fetchone()
    return bool(row and row['ready'])


def path_keys(path):
    # A conservative candidate index, independent of changing native case
    # flags. Native DirectoryComparison makes the final membership decision.
    path = lexical_path(path)
    instance = current_instance()
    from .paths import FIXED_ARTIFACT_SCOPES
    roots = {instance.directory(scope) for scope in FIXED_ARTIFACT_SCOPES}
    ancestors = [cleanup_location(p).casefold() if any(p.is_relative_to(root) for root in roots)
                 else p.as_posix().casefold() for p in (path, *path.parents)]
    return ancestors[0], ancestors


def overlaps(connection, path, *, comparison, kinds=None):
    key, ancestors = path_keys(path)
    native = lexical_path(path)
    legacy_key = native.as_posix().casefold()
    # Keep in-flight legacy claims discoverable until their owners settle them.
    if key != legacy_key:
        ancestors += [item.as_posix().casefold() for item in (native, *native.parents)]
    rows = connection.execute(f'SELECT * FROM {schema()}.directory_dependencies '
        'WHERE (path_key=ANY(%s::text[]) OR ancestors @> ARRAY[%s]::text[] OR ancestors @> ARRAY[%s]::text[]) '
        'AND (%s::text[] IS NULL OR kind=ANY(%s::text[]))', (ancestors, key, legacy_key, kinds, kinds)).fetchall()
    return [dict(row) for row in rows if comparison.overlaps(path, cleanup_path(row['location']))]
