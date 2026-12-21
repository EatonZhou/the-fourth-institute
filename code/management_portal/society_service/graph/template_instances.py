"""Application provenance belongs to the same commit as the resulting graph."""
from __future__ import annotations

import secrets
from psycopg.types.json import Jsonb


def install(c):
    if c.execute("SELECT to_regclass(current_schema() || '.template_instances') AS t").fetchone()['t']:
        return
    c.executescript("""
        CREATE TABLE template_instances (
            instance_id TEXT PRIMARY KEY,
            lineage_id TEXT NOT NULL REFERENCES lineages ON DELETE CASCADE,
            root_function_block_id TEXT REFERENCES function_blocks ON DELETE CASCADE,
            template_id TEXT NOT NULL, template_version INTEGER, arguments JSONB,
            created_at TIMESTAMPTZ, created_by TEXT,
            origin TEXT NOT NULL
        );
        CREATE INDEX template_instances_block ON template_instances(root_function_block_id);
        CREATE INDEX template_instances_recipe ON template_instances(template_id,template_version);
        CREATE INDEX template_instances_lineage ON template_instances(lineage_id);
        CREATE TABLE template_instance_elements (
            instance_id TEXT NOT NULL REFERENCES template_instances ON DELETE CASCADE,
            element_key TEXT NOT NULL, actual_element_id TEXT NOT NULL, actual_element_type TEXT NOT NULL,
            PRIMARY KEY(instance_id,element_key,actual_element_id)
        );
        CREATE INDEX template_elements_actual ON template_instance_elements(actual_element_id);
        INSERT INTO template_instances
            SELECT 'baseline:'||function_block_id,lineage_id,function_block_id,template_id,
                   CASE WHEN role_json->'source'->>'template_id'=template_id
                         AND role_json->'source'->>'version' ~ '^[0-9]{1,9}$'
                        THEN (role_json->'source'->>'version')::integer END,
                   NULL,created_at,created_by,'baseline'
              FROM function_blocks WHERE template_id IS NOT NULL;
        INSERT INTO template_instance_elements
            SELECT i.instance_id,coalesce(e.element_key,e.element_id),e.element_id,e.element_kind
              FROM template_instances i JOIN function_block_elements e
                ON i.root_function_block_id=e.function_block_id;
    """)


def capture(template, arguments, actor, *, elements=None, ungrouped=False):
    """Build a hook for the graph transaction. Record original keys, never current credentials."""
    def persist(c, lineage, outcome):
        root = None if ungrouped else (outcome if isinstance(outcome, str) else outcome.get('family_id') or outcome['id'])
        identity = 'ti_' + secrets.token_hex(12)
        c.execute("INSERT INTO template_instances(instance_id,lineage_id,root_function_block_id,"
                  "template_id,template_version,arguments,created_at,created_by,origin) "
                  "VALUES(%s,%s,%s,%s,%s,%s,CURRENT_TIMESTAMP,%s,'applied')",
                  (identity,lineage['lineage_id'],root,template['template_id'],template.get('version'),
                   Jsonb(arguments),actor))
        bindings = set(elements or ())
        if root:
            blocks = {b['id']: b for b in lineage['function_blocks']}
            parent = blocks[root]
            for block in (parent, *(blocks[bid] for bid in parent.get('family',{}).get('role_bindings',{}).values()
                                    if bid in blocks)):
                prefix = block.get('role',{}).get('key','')
                for item in block.get('elements',()):
                    key = item.get('key') or item['id']
                    bindings.add((f'{prefix}/{key}' if prefix else key, item['id'], item['kind']))
        if bindings:
            c.executemany("INSERT INTO template_instance_elements VALUES(%s,%s,%s,%s)",
                          [(identity,*binding) for binding in sorted(bindings)])
    return persist
