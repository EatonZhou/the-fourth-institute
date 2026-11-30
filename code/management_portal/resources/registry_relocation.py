"""Resource-owned rolling relocation. One physical table, explicit bounded DDL.

Install reopens either layout; only the maintenance entry moves objects. The
shared gate covers compatible statements through commit, and is not a service
stop. Pre-compatibility writers/installers must satisfy each owner's cutover
contract before maintenance is authorized.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from psycopg import sql
from management_common.portal.database import _database_schema


def name(schema, table):
    return sql.Identifier(schema, table).as_string()


def relation(c, schema, table):
    row = c.execute('SELECT c.oid,c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace '
                    'WHERE n.nspname=%s AND c.relname=%s', (schema,table)).fetchone()
    return tuple(row) if row else None


@dataclass(frozen=True)
class Relocation:
    legacy: str
    source: str
    target: str
    columns: tuple
    definition: str
    alias: bool = False

    @property
    def schemas(self):
        return _database_schema(self.legacy), _database_schema('resource_registry')

    def gate(self, c, *, exclusive=False):
        suffix = '' if exclusive else '_shared'
        c.execute(f'SELECT pg_advisory_xact_lock{suffix}(hashtextextended(%s,0))',
                  (self.schemas[0]+':registry-relocation',))

    def address(self, c):
        old,new=self.schemas
        target=relation(c,new,self.target)
        source=relation(c,old,self.source)
        if target and target[1]=='r' and (source is None or self.alias and source[1]=='v'):
            return name(new,self.target)
        if source and source[1]=='r' and target is None:
            return name(old,self.source)
        raise RuntimeError('Resource storage missing or conflicting; run the explicit owner preflight')

    @contextmanager
    def connection(self, db):
        with db.connect() as c:
            self.gate(c)
            yield c,self.address(c)

    def install(self, db):
        with db.install_schema() as c:
            self.gate(c,exclusive=True)
            old,new=self.schemas
            if not relation(c,old,self.source) and not relation(c,new,self.target):
                c.execute(f'CREATE TABLE {name(new,self.target)} ({self.definition})')
            return self.address(c)

    def inspect(self,c):
        old,new=self.schemas
        source,target=relation(c,old,self.source),relation(c,new,self.target)
        if source is None and target is None:
            return {'state':'fresh','table_oid':None}
        address=self.address(c)
        oid=c.execute('SELECT %s::regclass::oid',(address,)).fetchone()[0]
        columns=c.execute('SELECT attname,format_type(atttypid,atttypmod),attnotnull FROM pg_attribute '
                          'WHERE attrelid=%s AND attnum>0 AND NOT attisdropped ORDER BY attnum',(oid,)).fetchall()
        if [tuple(r) for r in columns]!=list(self.columns):
            raise RuntimeError('Unsupported Resource table columns')
        constraints=c.execute("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid=%s AND contype IN ('p','u') ORDER BY contype",(oid,)).fetchall()
        expected=['PRIMARY KEY (ordinal)','UNIQUE (change_id)'] if self.alias else ['PRIMARY KEY (type)']
        if [r[0] for r in constraints]!=expected:
            raise RuntimeError('Unsupported Resource keys')
        if not c.execute('SELECT relowner=current_user::regrole AND NOT relrowsecurity AND NOT relforcerowsecurity '
                         'AND NOT EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid=%s AND attacl IS NOT NULL) '
                         'FROM pg_class WHERE oid=%s',(oid,oid)).fetchone()[0]:
            raise RuntimeError('Custom owner/column privileges/RLS require explicit separate migration')
        if source and source[1]=='v':
            definition=c.execute('SELECT pg_get_viewdef(%s,true)',(source[0],)).fetchone()[0]
            expected='SELECT '+', '.join(self.target+'.'+col[0] for col in self.columns)+' FROM '+new+'.'+self.target+';'
            clean=lambda s: ''.join(s.replace('"','').replace(self.target+'.','').split())
            if clean(definition) not in (clean(expected),clean(expected.replace(new+'.',''))):
                raise RuntimeError('Legacy view is not the owner alias')
            if not c.execute("SELECT coalesce(reloptions,'{}') @> ARRAY['security_invoker=true'] FROM pg_class WHERE oid=%s",(source[0],)).fetchone()[0]:
                raise RuntimeError('Legacy alias must use invoker permissions')
            if c.execute("SELECT EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid=%s AND NOT tgisinternal) OR EXISTS(SELECT 1 FROM pg_rewrite WHERE ev_class=%s AND rulename<>'_RETURN')",(source[0],source[0])).fetchone()[0]:
                raise RuntimeError('Custom alias rules or triggers are unsupported')
        seq=c.execute('SELECT pg_get_serial_sequence(%s,%s)',(address,'ordinal')).fetchone()[0] if self.alias else None
        seq_oid=c.execute('SELECT %s::regclass::oid',(seq,)).fetchone()[0] if seq else None
        if self.alias and not seq_oid:raise RuntimeError('Content ordinal must retain its owned sequence')
        return {'state':'legacy' if target is None else 'bridged' if source else 'current',
                'table_oid':oid,'sequence_oid':seq_oid,'table':address,
                'rows':c.execute(f'SELECT count(*) FROM {address}').fetchone()[0]}

    def move(self,c,*,rollback=False,retired=False):
        c.execute("SET LOCAL lock_timeout='1s'")
        c.execute("SET LOCAL statement_timeout='10s'")
        self.gate(c,exclusive=True)
        status=self.inspect(c)
        if status['state']=='fresh':raise RuntimeError('Install fresh storage before migration')
        if rollback and status['state']=='legacy' or not rollback and status['state'] in ('current','bridged'):
            return status
        if not rollback and not retired:
            raise RuntimeError('Confirm retired legacy installers' if self.alias else 'Confirm retired legacy writers and installers')
        old,new=self.schemas
        src_schema,src_table,dst_schema,dst_table=(new,self.target,old,self.source) if rollback else (old,self.source,new,self.target)
        c.execute(f'LOCK TABLE {name(src_schema,src_table)} IN ACCESS EXCLUSIVE MODE')
        c.execute(sql.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(sql.Identifier(dst_schema)))
        # Preserve table and sequence ACLs. Refuse to broaden namespace access.
        grants=c.execute("SELECT CASE WHEN x.grantee=0 THEN 'PUBLIC' ELSE x.grantee::regrole::text END,x.privilege_type,x.is_grantable "
                         "FROM pg_class r CROSS JOIN LATERAL aclexplode(coalesce(r.relacl,acldefault('r',r.relowner))) x "
                         'WHERE r.oid=%s AND x.grantee<>r.relowner',(status['table_oid'],)).fetchall()
        for role,priv,grantable in grants:
            if self.alias and priv not in ('SELECT','INSERT','UPDATE','DELETE'):
                raise RuntimeError('Unsupported view privilege; no privilege changes performed')
            if role=='PUBLIC' or not c.execute('SELECT has_schema_privilege(%s,%s,\'USAGE\')',(role,dst_schema)).fetchone()[0]:
                raise RuntimeError('Target namespace privilege needs explicit owner decision')
        if rollback and status['state']=='bridged':c.execute(f'DROP VIEW {name(old,self.source)}')
        c.execute(f'ALTER TABLE {name(src_schema,src_table)} SET SCHEMA '+sql.Identifier(dst_schema).as_string())
        if src_table!=dst_table:c.execute(f'ALTER TABLE {name(dst_schema,src_table)} RENAME TO '+sql.Identifier(dst_table).as_string())
        if not rollback and self.alias:
            c.execute(f'CREATE VIEW {name(old,self.source)} WITH (security_invoker=true) AS SELECT * FROM {name(new,self.target)}')
            # Default privileges may differ from those of the original relation.
            defaults=c.execute("SELECT DISTINCT CASE WHEN x.grantee=0 THEN 'PUBLIC' ELSE x.grantee::regrole::text END "
                               "FROM pg_class r CROSS JOIN LATERAL aclexplode(coalesce(r.relacl,acldefault('r',r.relowner))) x "
                               'WHERE r.oid=%s::regclass AND x.grantee<>r.relowner',(name(old,self.source),)).fetchall()
            for (role,) in defaults:
                who='PUBLIC' if role=='PUBLIC' else sql.Identifier(role).as_string()
                c.execute(f'REVOKE ALL ON {name(old,self.source)} FROM {who}')
            for role,priv,grantable in grants:
                c.execute(f'GRANT {priv} ON {name(old,self.source)} TO '+sql.Identifier(role).as_string()+(' WITH GRANT OPTION' if grantable else ''))
        result=self.inspect(c)
        if result['table_oid']!=status['table_oid'] or result['sequence_oid']!=status['sequence_oid']:
            raise RuntimeError('Resource object identity changed')
        return result
