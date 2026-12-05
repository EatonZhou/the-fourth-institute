"""Portable DDL for the directory dependencies rebuilt by offline installation."""

from __future__ import annotations

import re


# Match the attached relation and function as well as the trigger name.
# Strip source-local guards on restore, including the retired Society writer fence.
_REBUILT_TRIGGERS = {
    (schema, table, "directory_writer_fence", "fence_" + table)
    for schema in ("lineage", "society")
    for table in ("lineage_nodes", "lineages", "residents")
} | {
    ("resource_registry", "content_directory_records", "directory_dependency_guard", "guard_resource"),
    ("resource_registry", "repo_records", "directory_dependency_guard", "guard_resource"),
    ("resource_registry", "article_registration_records", "directory_dependency_guard", "guard_resource"),
    ("resource_registry", "report_records", "directory_dependency_guard", "guard_resource"),
    ("workspace", "workspaces", "directory_dependency_guard", "guard_workspace"),
}



# Old, already generated SQL can contain this guard. Remove only its DDL when
# materializing such an archive; the current source catalog has no such table.
_ARCHIVE_TRIGGERS = _REBUILT_TRIGGERS | {
    ("resource_registry", "registry_documents", "directory_dependency_guard", "guard_resource"),
}


def rebuilt_trigger_oids(connection, schemas, directory_schema):
    """Find source-local declarations by catalog identity in the export snapshot."""
    logical = {physical: name for name, physical in schemas.items()}
    return {
        (str(row["classid"]), str(row["objid"]))
        for row in connection.execute("""
            SELECT 'pg_trigger'::regclass::oid AS classid, t.oid AS objid,
                   n.nspname AS schema, c.relname AS relation,
                   t.tgname AS trigger, p.proname AS function
            FROM pg_trigger t
            JOIN pg_proc p ON p.oid=t.tgfoid
            JOIN pg_namespace fn ON fn.oid=p.pronamespace
            JOIN pg_class c ON c.oid=t.tgrelid
            JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE NOT t.tgisinternal AND fn.nspname=%s AND n.nspname=ANY(%s)
        """, (directory_schema, list(logical))).fetchall()
        if (logical[row["schema"]], row["relation"], row["trigger"], row["function"]) in _REBUILT_TRIGGERS
    }


_IDENTIFIER = r'(?:"(?:[^"]|"")+"|[a-z_][a-z0-9_$]*)'
_DOLLAR = r'\$(?:[a-zA-Z_][a-zA-Z0-9_]*)?\$'
_DIRECTORY = r'(?:[a-z_][a-z0-9_]*_)?directory_lifecycle'
_TRIGGER = re.compile(
    rf'CREATE TRIGGER (?P<trigger>{_IDENTIFIER}) [^;\r\n]*? ON (?P<schema>{_IDENTIFIER})\.(?P<relation>{_IDENTIFIER})'
    rf' FOR EACH ROW EXECUTE (?:FUNCTION|PROCEDURE) (?P<directory>{_IDENTIFIER})\.(?P<function>{_IDENTIFIER})\(\);'
)
_FENCE = re.compile(
    rf'CREATE FUNCTION (?:"(?:lineage|society)"|lineage|society)\.(?:workspace_binding_active_v[23]|workspace_binding_move_v3)'
    rf'\(\)\s+RETURNS trigger\s+LANGUAGE plpgsql\s+AS (?P<delimiter>{_DOLLAR})'
)
_LOCK_KEY = re.compile(rf"""(hashtextextended\(')"{_DIRECTORY}"(\.cleanup:paths',\s*0\))""")
_TOKEN = re.compile(rf"""--[^\r\n]*|/\*|{_DOLLAR}|(?<![\w$])[eE]'|'|"|^CREATE (?:TRIGGER|FUNCTION) """, re.M)
_COMMENT = re.compile(r"/\*|\*/")
_STRING = {
    "'": re.compile(r"'(?:[^']|'')*'"),
    '"': re.compile(r'"(?:[^"]|"")*"'),
    "e'": re.compile(r"'(?:[^'\\]|''|\\[\s\S])*'"),
}


def _identifier(value):
    return value[1:-1].replace('""', '"') if value.startswith('"') else value


def portable_restore_sql(text: str) -> str:
    """Materialize known legacy pg_dump DDL without editing data or the seed file."""
    position = emitted = 0
    pieces = []
    while token := _TOKEN.search(text, position):
        value = token.group()
        position = token.end()
        if value.startswith("--"):
            continue
        if value == "/*":
            depth = 1
            while depth and (comment := _COMMENT.search(text, position)):
                depth += 1 if comment.group() == "/*" else -1
                position = comment.end()
            if depth:
                break
        elif value.startswith("$"):
            end = text.find(value, position)
            if end < 0:
                break
            position = end + len(value)
        elif value.lower() in _STRING:
            quote = _STRING[value.lower()].match(text, position - 1)
            if quote is None:
                break
            position = quote.end()
        elif value == "CREATE TRIGGER " and (trigger := _TRIGGER.match(text, token.start())):
            fields = {key: _identifier(field) for key, field in trigger.groupdict().items()}
            rule = tuple(fields[key] for key in ("schema", "relation", "trigger", "function"))
            if rule in _ARCHIVE_TRIGGERS and re.fullmatch(_DIRECTORY, fields["directory"]):
                pieces.append(text[emitted:token.start()])
                position = emitted = trigger.end()
        elif value == "CREATE FUNCTION " and (fence := _FENCE.match(text, token.start())):
            delimiter = fence["delimiter"]
            end = text.find(delimiter, fence.end())
            if end < 0:
                break
            body = _LOCK_KEY.sub(r'\1"directory_lifecycle"\2', text[fence.end():end])
            pieces.extend((text[emitted:fence.end()], body))
            emitted = end
            position = end + len(delimiter)
    return "".join((*pieces, text[emitted:]))
