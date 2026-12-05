"""Count stored schema labels by relation, column and tag on an explicit target."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re

import psycopg
from psycopg import sql

TAG = r'^(tfi\.[A-Za-z0-9_.-]+\.v[0-9]+|lineage-folder-v3)$'
EXCLUDED = {'tfi.execution-request.v8', 'tfi.message-origin.v1', 'tfi.message-origin.v2'}
TYPE_KEYS = ('schema', 'folder_schema', 'collector_contract', 'protocol')


def counts(connection, schemas):
    visible = connection.execute('SELECT nspname FROM pg_namespace WHERE nspname=ANY(%s)', (schemas,)).fetchall()
    missing = set(schemas) - {name for name, in visible}
    if missing:
        raise ValueError('Unknown physical schema: ' + ', '.join(sorted(missing)))
    columns = connection.execute("""
        SELECT n.nspname, r.relname, a.attname, t.typname
        FROM pg_class r JOIN pg_namespace n ON n.oid=r.relnamespace
        JOIN pg_attribute a ON a.attrelid=r.oid JOIN pg_type t ON t.oid=a.atttypid
        WHERE n.nspname=ANY(%s) AND r.relkind='r' AND a.attnum>0 AND NOT a.attisdropped
          AND (t.typname IN ('json','jsonb') OR a.attname=ANY(%s))
        ORDER BY 1,2,3""", (schemas, list(TYPE_KEYS))).fetchall()
    result = []
    for schema, table, column, typename in columns:
        name = sql.Identifier(column)
        relation = sql.Identifier(schema, table)
        if typename in ('json', 'jsonb'):
            # Inspect only string values of structural fields. Embedded text is opaque.
            expr = sql.SQL("""SELECT value #>> '{{}}' AS tag FROM {} CROSS JOIN LATERAL
                jsonb_path_query({}::jsonb, 'strict $.** ? (@.type() == "object").keyvalue() ? (@.key == "schema" || @.key == "folder_schema" || @.key == "collector_contract" || @.key == "protocol").value',
                                 '{{}}',true) tag_value(value)""").format(relation, name)
        else:
            expr = sql.SQL('SELECT {}::text AS tag FROM {}').format(name, relation)
        query = sql.SQL('SELECT tag,count(*) FROM ({}) labels WHERE tag ~ %s GROUP BY tag').format(expr)
        for tag, count in connection.execute(query, (TAG,)):
            if tag not in EXCLUDED:
                result.append({'schema': schema, 'table': table, 'column': column, 'type': tag, 'count': count})
    return result


def file_counts(path):
    """Read an explicitly selected owner file, without including its values in the report."""
    import yaml
    labels = Counter()
    ancestors = set()

    def visit(value):
        if not isinstance(value, (dict, list)):
            return
        if id(value) in ancestors:
            raise ValueError('Recursive YAML alias in ' + str(path))
        ancestors.add(id(value))
        if isinstance(value, list):
            for child in value:
                visit(child)
        else:
            for key, child in value.items():
                if key in TYPE_KEYS and isinstance(child, str) and child not in EXCLUDED and re.fullmatch(TAG, child):
                    labels[child] += 1
                elif isinstance(child, (list, dict)):
                    visit(child)
        ancestors.remove(id(value))

    with path.open(encoding='utf-8') as source:
        if path.suffix == '.jsonl':
            for line in source:
                if line.strip():
                    visit(json.loads(line))
        elif path.suffix == '.json':
            visit(json.load(source))
        elif path.suffix in ('.yaml', '.yml'):
            for document in yaml.safe_load_all(source):
                visit(document)
        elif path.suffix == '.md':
            if source.readline().strip() == '---':
                header = []
                for line in source:
                    if line.strip() == '---':
                        visit(yaml.safe_load(''.join(header)))
                        break
                    header.append(line)
                else:
                    raise ValueError('Unterminated front matter in ' + str(path))
        else:
            raise ValueError('Unsupported owner file: ' + str(path))
    return [{'file': str(path), 'type': k, 'count': v} for k, v in sorted(labels.items())]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--service')
    parser.add_argument('--schema', action='append', default=[], help='application schema to inspect; repeatable')
    parser.add_argument('--file', type=Path, action='append', default=[], help='explicit editable owner document')
    parser.add_argument('--expect-clear', action='store_true', help='exit nonzero if numeric type tags were found')
    args = parser.parse_args()
    if bool(args.service) != bool(args.schema) or not (args.service or args.file):
        parser.error('Select a service and its schemas, or one or more explicit files')
    result = []
    if args.service:
        with psycopg.connect(service=args.service) as c:
            c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            c.execute('SET LOCAL row_security=off')
            result.extend(counts(c, args.schema))
    for path in args.file:
        result.extend(file_counts(path))
    print(json.dumps(result, ensure_ascii=False))
    if args.expect_clear and result:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
