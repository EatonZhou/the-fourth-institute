"""Replace the retired Family view projection and retain its privilege graph."""
from psycopg import sql


def privileges(connection, view_schema='society_releasing'):
    address = sql.Identifier(view_schema, 'families').as_string(connection)
    rows = connection.execute("""WITH items AS (
        SELECT NULL::text AS col, coalesce(relacl, acldefault('r', relowner)) AS acl FROM pg_class WHERE oid=to_regclass(%s)
        UNION ALL SELECT attname,attacl FROM pg_attribute WHERE attrelid=to_regclass(%s) AND NOT attisdropped AND attacl IS NOT NULL)
        SELECT col,pg_get_userbyid(grantor) AS grantor,
               CASE WHEN grantee=0 THEN NULL ELSE pg_get_userbyid(grantee) END AS grantee,
               privilege_type,is_grantable FROM items CROSS JOIN LATERAL aclexplode(acl)""", (address, address))
    return {(r['col'], r['grantor'], r['grantee'], r['privilege_type'], r['is_grantable']) for r in rows}


def replace_family_view(connection, snapshot, society, view_schema):
    view = sql.Identifier(view_schema, 'families')
    address = view.as_string(connection)
    columns = snapshot.STRUCTURE_COLUMNS['families']
    old = privileges(connection, view_schema)
    if any(col and col not in columns for col, *_ in old):
        raise ValueError('A retired Family column has explicit grants')
    metadata = connection.execute("""SELECT pg_get_userbyid(relowner) AS owner,reloptions,
        current_user AS operator FROM pg_class WHERE oid=to_regclass(%s)""", (address,)).fetchone()
    connection.execute(sql.SQL('DROP VIEW {}').format(view))
    projection = sql.SQL(', ').join(map(sql.Identifier, columns))
    snapshot._install_view(connection, view_schema, 'families',
                           sql.SQL('SELECT {} FROM {}').format(projection, sql.Identifier(society, 'families')))
    connection.execute(sql.SQL('ALTER VIEW {} OWNER TO {}').format(view, sql.Identifier(metadata['owner'])))
    # Default privileges on a newly created object may have changed since installation.
    existing = privileges(connection, view_schema)
    def modify(entry, command):
        column, grantor, grantee, privilege, grantable = entry
        connection.execute(sql.SQL('SET LOCAL ROLE {}').format(sql.Identifier(grantor)))
        name = sql.SQL(privilege)  # pg_catalog.aclexplode privilege name
        if column:
            name += sql.SQL(' ({})').format(sql.Identifier(column))
        recipient = sql.SQL('PUBLIC') if grantee is None else sql.Identifier(grantee)
        if command == 'revoke':
            query = sql.SQL('REVOKE {} ON {} FROM {}').format(name, view, recipient)
        else:
            query = sql.SQL('GRANT {} ON {} TO {}').format(name, view, recipient)
            if grantable:
                query += sql.SQL(' WITH GRANT OPTION')
        connection.execute(query)
        connection.execute(sql.SQL('SET LOCAL ROLE {}').format(sql.Identifier(metadata['operator'])))
    for entry in existing - old:
        modify(entry, 'revoke')
    # Apply owner grants first. Re-read after each round so delegated grantors
    # can issue their grants only once the original grant option is in place.
    pending = old - privileges(connection, view_schema)
    while pending:
        prior = pending
        current = privileges(connection, view_schema)
        for entry in pending:
            column, grantor, _, privilege, _ = entry
            if grantor == metadata['owner'] or any(grantee == grantor and kind == privilege and option and
                    (col is None or col == column) for col, _, grantee, kind, option in current):
                modify(entry, 'grant')
        pending = old - privileges(connection, view_schema)
        if prior == pending:
            raise ValueError('Cannot recreate the delegated Family view grants')
    options = metadata['reloptions'] or []
    if not any(option.startswith('security_invoker=') for option in options):
        connection.execute(sql.SQL('ALTER VIEW {} RESET (security_invoker)').format(view))
    for option in options:
        name, value = option.split('=', 1)
        connection.execute(sql.SQL('ALTER VIEW {} SET ({} = {})').format(view, sql.Identifier(name), sql.Literal(value)))
    actual = connection.execute('SELECT pg_get_userbyid(relowner) AS owner,reloptions FROM pg_class WHERE oid=to_regclass(%s)', (address,)).fetchone()
    if privileges(connection, view_schema) != old or actual['owner'] != metadata['owner'] or set(actual['reloptions'] or []) != set(options):
        raise ValueError('Family view privileges or options differ after replacement')
