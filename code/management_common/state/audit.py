"""Read-only state protocol diagnostics. Catalog facts and source candidates are separate."""
from __future__ import annotations

import re

from .registry import _identifier, physical_name, trigger_names


def catalog_report(conn, entries):
    declared = {physical_name(table.name): table for entry in entries for table in entry.tables}
    expected = {(physical_name(rule.table), name)
                for entry in entries for rule in entry.notifications for name in trigger_names(rule)}
    objects = [obj for entry in entries for obj in entry.objects]
    by_table = {}
    for obj in objects:
        by_table.setdefault(physical_name(obj.table), []).append(obj)
    rows = conn.execute("""
        SELECT n.nspname || '.' || c.relname AS relation, pg_stat_get_tuples_inserted(c.oid) AS inserts,
               c.reltuples::bigint, array_agg(a.attname ORDER BY a.attnum)
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
        WHERE c.relkind IN ('r','p') AND n.nspname !~ '^pg_' AND n.nspname<>'information_schema'
        GROUP BY c.oid,n.nspname,c.relname,c.reltuples
    """).fetchall()
    # Accept a plain psycopg cursor, dict_row, or the Portal positional row adapter.
    def fields(row):
        return tuple(row.values()) if isinstance(row, dict) else tuple(row)

    inventory = {name: (insertions, estimate, set(columns))
                 for name, insertions, estimate, columns in map(fields, rows)}
    installed = {fields(r) for r in conn.execute("""
        SELECT n.nspname || '.' || c.relname AS rel,t.tgname FROM pg_trigger t
        JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE NOT t.tgisinternal AND t.tgenabled IN ('A','O')
    """)}
    foreign_keys = []
    for row in conn.execute("""
        SELECT n.nspname || '.' || c.relname AS source, tn.nspname || '.' || tc.relname AS target,
               con.conname, con.confdeltype FROM pg_constraint con
        JOIN pg_class c ON c.oid=con.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace
        JOIN pg_class tc ON tc.oid=con.confrelid JOIN pg_namespace tn ON tn.oid=tc.relnamespace
        WHERE con.contype='f'
    """):
        source, target, name, action = fields(row)
        for obj in by_table.get(target, ()):
            explicit = {physical_name(t) for t in obj.explicit_delete}
            cascade = {physical_name(t) for t in obj.cascade}
            if (source in declared and declared[source].purpose == "history"
                    or (source not in explicit and (action != "c" or source not in cascade))):
                foreign_keys.append((source, target, name, action))
                break
    residual = {}
    deleted = physical_name("resource_registry.deleted_identities")
    if deleted in inventory and {"resource_id","kind"} <= inventory[deleted][2]:
        for obj in objects:
            for rows in obj.derived:
                table = physical_name(rows.table)
                if table not in inventory:
                    continue
                column = _identifier(rows.foreign_id)
                cursor = conn.execute(f'SELECT count(*) AS rows FROM {table} t JOIN {deleted} d '
                                      f'ON d.kind=%s AND d.resource_id=t."{column}"', (obj.kind,))
                residual[(obj.kind + "/" + rows.table)] = fields(cursor.fetchone())[0]
    return {
        "deleted_object_derived_rows": residual,
        "undeclared_tables": sorted(inventory.keys() - declared.keys()),
        "missing_tables": sorted(declared.keys() - inventory.keys()),
        "missing_notification_triggers": sorted(expected - installed),
        "foreign_keys_for_review": sorted(foreign_keys),
        "no_inserts_since_statistics_reset": sorted(t for t, (n, _, _) in inventory.items() if not n),
        "estimated_single_row": sorted(t for t, (_, n, _) in inventory.items() if n == 1),
        "lifecycle_table_candidates": sorted(t for t, (_, _, cols) in inventory.items()
                                             if t != physical_name("business_tasks.tasks") and
                                             {"lease_until", "state"} <= cols),
        "receipt_or_intent_candidates": sorted(t for t in inventory
                                              if re.search(r'(?:_intents|_receipts|_guards)$', t)),
        "notification_queue_usage": fields(conn.execute("SELECT pg_notification_queue_usage() AS usage").fetchone())[0],
    }


def source_report(repo, entries, unowned_tables=()):
    """Flag potential bypasses for owner review (including dynamically constructed SQL)."""
    relations = {t.name.rsplit(".", 1)[1] for entry in entries for t in entry.tables}
    relations.update(t.rsplit(".", 1)[1] for t in unowned_tables)
    referenced = set()
    terms = re.compile(r'\b\w+\b')
    mutation = re.compile(r'\b(?:insert\s+into|update|delete\s+from)\s+(?:[\w"{}.]+\.)?"?'
                          r'(tasks|conversation_states|deleted_identities|changes)\b', re.I)
    timer = re.compile(r'\b(?:setInterval|sleep|wait)\s*\(\s*\d')
    bypasses = []
    timers = []
    for path in sorted(repo.product_files()):
        if not path.endswith((".py", ".js", ".mjs", ".sql")):
            continue
        source = repo.read(path)
        # Declarative inventory by itself is not a runtime reader/writer.
        if path.endswith(".py") and "StateDeclaration(" in source:
            import ast
            tree = ast.parse(source)
            declaration_lines = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "StateDeclaration":
                    declaration_lines.update(range(node.lineno, node.end_lineno + 1))
            source = "\n".join("" if i in declaration_lines else line
                               for i, line in enumerate(source.splitlines(), start=1))
        referenced.update(relations.intersection(terms.findall(source)))
        if not path.startswith(("management_common/tasks/", "management_common/state/")):
            for match in mutation.finditer(source):
                bypasses.append((path, source.count("\n", 0, match.start()) + 1, match[1]))
        if timer.search(source) and re.search(r'\.execute\(|fetch\(', source):
            timers.append(path)
    return {"unreferenced_table_candidates": sorted(relations - referenced),
            "direct_write_candidates": bypasses, "polling_candidates": timers}
