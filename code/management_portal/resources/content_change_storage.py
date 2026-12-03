"""Content history layout; no payload is a default portable release selection."""
from .registry_relocation import Relocation

LAYOUT=Relocation('resource_content_changes','content_changes','content_changes',(
    ('ordinal','bigint',True),('change_id','text',True),('execution_id','text',True),
    ('actor','text',True),('payload','jsonb',True)),
    'ordinal BIGSERIAL PRIMARY KEY, change_id TEXT UNIQUE NOT NULL, '
    'execution_id TEXT NOT NULL, actor TEXT NOT NULL, payload JSONB COMPRESSION lz4 NOT NULL',alias=True)


def install(db):
    LAYOUT.install(db)
    # Existing indexes are retained. New secondary indexes are optional explicit
    # concurrent maintenance, not a write-blocking scan during service startup.
