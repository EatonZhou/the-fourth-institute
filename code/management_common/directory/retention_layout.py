"""Artifact storage layout. Install compatibility; only maintenance moves rows.

Both names address one physical table. Keep the old name for running workers;
leases retain their original namespace independently of this database layout.
"""
from ..portal.database import _database_schema


def names():
    return tuple('"' + _database_schema(s) + '".artifacts'
                 for s in ('directory_retention', 'directory_lifecycle'))


def kind(connection, table):
    row = connection.execute('SELECT relkind FROM pg_class WHERE oid=to_regclass(%s)',
                             (table,)).fetchone()
    return row[0] if row else None


def physical_table(connection):
    tables = [t for t in names() if kind(connection, t) == 'r']
    if len(tables) != 1:
        raise RuntimeError('Artifact layout requires exactly one physical owner table')
    return tables[0]


def check_alias_permissions(connection, table):
    """A full-row invoker view cannot reproduce column-only base privileges.

    Refuse that unsupported layout; never grant additional table privileges to
    make the migration pass. The caller's transaction leaves the old layout intact.
    """
    partial = connection.execute("""SELECT 1 FROM pg_attribute att
        CROSS JOIN LATERAL aclexplode(att.attacl) a
        WHERE att.attrelid=to_regclass(%s) AND att.attnum>0 AND NOT att.attisdropped
        AND CASE WHEN a.grantee=0 THEN true
                 ELSE NOT has_table_privilege(a.grantee,att.attrelid,a.privilege_type) END
        LIMIT 1""", (table,)).fetchone()
    if partial:
        raise RuntimeError('Artifact column-only privileges require a separate compatibility contract')


def alias(connection, view, table):
    check_alias_permissions(connection, table)
    # SECURITY INVOKER preserves table ACL/RLS checks for historical callers.
    connection.execute(f'CREATE VIEW {view} WITH (security_invoker=true) AS SELECT * FROM {table}')
    # Preserve explicit table grants; do not widen schema privileges.
    rows = connection.execute('''SELECT CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE quote_ident(r.rolname) END,
        a.privilege_type,a.is_grantable FROM pg_class c
        CROSS JOIN LATERAL aclexplode(coalesce(c.relacl,acldefault('r',c.relowner))) a
        LEFT JOIN pg_roles r ON r.oid=a.grantee WHERE c.oid=to_regclass(%s)''', (table,)).fetchall()
    for role, privilege, grantable in rows:
        if privilege in {'SELECT','INSERT','UPDATE','DELETE'}:
            connection.execute(f'GRANT {privilege} ON {view} TO {role}' +
                               (' WITH GRANT OPTION' if grantable else ''))


def install_layout(connection, ddl):
    old, new = names()
    # Same init lock as old installers. Startup never migrates an existing table.
    connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (old,))
    for table in (old, new):
        connection.execute(f'CREATE SCHEMA IF NOT EXISTS {table.rsplit(".",1)[0]}')
    kinds = [kind(connection, t) for t in (old, new)]
    if kinds == [None, None]:
        connection.executescript(ddl.replace('CREATE TABLE IF NOT EXISTS artifacts',
                                             f'CREATE TABLE IF NOT EXISTS {new}'))
    table = physical_table(connection)
    view = new if table == old else old
    if kind(connection, view) is None:
        alias(connection, view, table)
    elif kind(connection, view) != 'v':
        raise RuntimeError('Unexpected artifact compatibility relation')
    # Refuse unrelated views, rather than silently reading a second authority.
    dependencies = connection.execute('''SELECT DISTINCT d.refobjid FROM pg_rewrite r
        JOIN pg_depend d ON d.objid=r.oid AND d.classid='pg_rewrite'::regclass
        WHERE r.ev_class=to_regclass(%s) AND d.refclassid='pg_class'::regclass
        AND d.refobjid<>r.ev_class''', (view,)).fetchall()
    oid = connection.execute('SELECT to_regclass(%s)::oid', (table,)).fetchone()[0]
    if {row[0] for row in dependencies} != {oid}:
        raise RuntimeError('Artifact compatibility view does not reference the owner')
