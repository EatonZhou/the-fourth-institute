"""Type-state layout. The CAS lock identity stays in the legacy logical domain."""
from .registry_relocation import Relocation

LAYOUT=Relocation('resource_types','state','resource_type_state',(
    ('type','text',True),('enabled','boolean',True),('version','integer',True),
    ('updated_at','timestamp with time zone',True),('updated_by','text',True)),
    'type TEXT PRIMARY KEY, enabled BOOLEAN NOT NULL, version INTEGER NOT NULL, '
    'updated_at TIMESTAMPTZ NOT NULL, updated_by TEXT NOT NULL')


def lock_type(c,kind):
    c.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s || %s,0))',(LAYOUT.schemas[0],kind))
