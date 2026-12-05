"""Owner-declared references to objects deleted in a different domain."""
from dataclasses import dataclass

from .registry import physical_name


@dataclass(frozen=True)
class Reference:
    table: str
    kind: str
    # Trusted owner SQL: t is the dependent row, d is the verified deletion.
    predicate: str
    reset: str = ""

    def matches(self, source):
        kind = "" if self.kind == "*" else f"AND d.kind='{self.kind}' "
        return (f"EXISTS (SELECT 1 FROM {source} d WHERE d.resource_id <> '' "
                f"{kind}AND ({self.predicate}))")

    def mutate(self, conn, source, params=()):
        table = physical_name(self.table)
        operation = f"UPDATE {table} t SET {self.reset}" if self.reset else f"DELETE FROM {table} t"
        return conn.execute(f"{operation} WHERE {self.matches(source)}", params)


def cleanup(rules, objects):
    from collections import defaultdict
    from management_common.portal.database import portal_database

    ids = defaultdict(set)
    for obj in objects:
        if not obj['resource_id']:
            raise ValueError('Empty deletion target')
        ids[obj['kind']].add(obj['resource_id'])
    for schema in dict.fromkeys(rule.table.split('.')[0] for rule in rules):
        applicable = [r for r in rules if r.table.startswith(schema + '.') and (r.kind == '*' or r.kind in ids)]
        if applicable:
            with portal_database(schema=schema).transaction() as conn:
                for rule in applicable:
                    source = '(SELECT %s::text AS kind, unnest(%s::text[]) AS resource_id)'
                    for kind in ids if rule.kind == '*' else (rule.kind,):
                        rule.mutate(conn, source, (kind, sorted(ids[kind])))
