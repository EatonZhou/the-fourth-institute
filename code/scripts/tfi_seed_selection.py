"""Select optional cases from an inventoried, exporter-generated seed.

Only the exporter's literal INSERT format is accepted. DDL and retained rows
stay byte-for-byte intact, except the selected projects in their aggregate
registry document; this never connects to an installed database.
"""
from __future__ import annotations

from copy import deepcopy
import csv
import hashlib
import json
from pathlib import Path
import re

LENIA_PROJECT = "元胞自动机研究"
INSERT = re.compile(r'^INSERT INTO "([^"]+)"\."([^"]+)" \(([^\n]+?)\) VALUES \(', re.M)
LITERAL = re.compile(r"\s*(?:E'(?P<escaped>(?:''|\\.|[^'\\])*)'|'(?P<string>(?:''|[^'])*)'|(?P<scalar>NULL|true|false|-?\d+(?:\.\d+)?))(?:\s*::[a-zA-Z_][a-zA-Z_0-9 ]*(?:\[\])?)?\s*", re.S)


def decode_string(value, escaped):
    value = value.replace("''", "'")
    if not escaped:
        return value
    escapes = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "\\": "\\", "'": "'"}
    return re.sub(r"\\(.)", lambda m: escapes.get(m[1], m[1]), value, flags=re.S)


def _insert_values(text, match):
    columns = re.findall(r'"([^"]+)"', match[3])
    values, spans, position = [], [], match.end()
    while True:
        token = LITERAL.match(text, position)
        if token is None:
            raise ValueError(f"Unsupported seed SQL literal at {position}")
        if token['scalar'] is not None:
            value = {"NULL": None, "true": True, "false": False}.get(token['scalar'], token['scalar'])
        else:
            value = decode_string(token['escaped'] if token['escaped'] is not None else token['string'],
                                  token['escaped'] is not None)
            if (match[1], match[2]) == ('workbenches', 'versions') and columns[len(values)] == 'project_ids':
                if not value.startswith('{') or not value.endswith('}'):
                    raise ValueError('Expected a one-dimensional PostgreSQL project ID array')
                value = next(csv.reader([value[1:-1]], escapechar=chr(92), doublequote=False, strict=True))
            elif value.startswith(('{', '[')):
                try:
                    value = json.loads(value)
                except ValueError:
                    pass
        values.append(value)
        spans.append((position, token.end()))
        position = token.end()
        if text[position:position + 2] == ');':
            position += 2
            break
        if text[position:position + 1] != ',':
            raise ValueError(f"Unsupported seed SQL row at {position}")
        position += 1
    if len(columns) != len(values):
        raise ValueError("Seed SQL columns and values differ")
    return dict(zip(columns, values)), dict(zip(columns, spans)), position


def inserts(text):
    """Parse literal rows while skipping INSERT-looking text inside strings."""
    position = 0
    while match := INSERT.search(text, position):
        if re.search(r'^INSERT\s', text[position:match.start()], re.M):
            raise ValueError('Unsupported seed INSERT format')
        row, _, position = _insert_values(text, match)
        schema = "society" if match[1] == "lineage" else match[1]
        yield match.start(), position, (schema, match[2]), row
    if re.search(r'^INSERT\s', text[position:], re.M):
        raise ValueError('Unsupported seed INSERT format')


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)


def selection(sql, manifest):
    rows = list(inserts(sql))
    if not rows:
        raise ValueError("Seed has no supported export rows")
    removed = {LENIA_PROJECT}
    # Follow ownership from project -> lineage -> node/resident -> workspace,
    # and from project -> published workbench and resource registry document.
    owners = {
        ('society', 'lineages'): ('project_id', 'lineage_id'),
        ('society', 'lineage_nodes'): ('lineage_id', 'node_id'),
        ('society', 'residents'): ('resident_id', 'owned_workspace_id'),
        ('workspace', 'workspaces'): ('owner_id', 'workspace_id'),
        ('society', 'function_blocks'): ('lineage_id', 'function_block_id'),
        ('society', 'families'): ('lineage_id', 'family_id'),
        ('society', 'lineage_edges'): ('lineage_id', 'edge_id'),
    }
    memberships = {}
    for _, _, table, row in rows:
        if table == ('workbenches', 'versions'):
            memberships.setdefault(row['app_id'], set()).update(row['project_ids'])
    removed.update(app for app, projects in memberships.items() if projects == {LENIA_PROJECT})
    retained_builds = set()
    while True:
        before = len(removed)
        for _, _, table, row in rows:
            if table in owners:
                owner, identity = owners[table]
                if row.get(owner) in removed and row.get(identity):
                    removed.add(row[identity])
            if table in {('resource_registry', 'repo_records'), ('resource_registry', 'discovery_descriptors')}:
                document = row['document_json']
                if isinstance(document, dict):
                    projects = document.get('project_ids', []) or [document.get('project') or document.get('project_id')]
                    if projects and set(projects) <= {LENIA_PROJECT}:
                        removed.add(row['document_id'])
        if len(removed) == before:
            break
    edits, paths = [], set()
    for start, end, table, row in rows:
        if (table == ('resource_registry', 'project_registration_records')
                and row.get('collection') == 'project_registry' and row.get('document_id') == 'projects'):
            # This row owns all projects, not just the optional case. Dropping
            # it also hides retained knowledge from the resource index and
            # makes permission completion mistake those objects for deletions.
            document = row['document_json']
            projects = [project for project in document['projects'] if project['id'] not in removed]
            if projects != document['projects']:
                _, spans, _ = _insert_values(sql, INSERT.match(sql, start))
                begin, finish = spans['document_json']
                literal = json.dumps({**document, 'projects': projects}, ensure_ascii=False).replace("'", "''")
                edits.append((begin, finish, "'" + literal + "'::jsonb"))
            continue
        membership_edit = None
        if table == ('workbenches', 'versions') and row['app_id'] not in removed:
            retained = [project for project in row['project_ids'] if project not in removed]
            if retained != row['project_ids']:
                _, spans, _ = _insert_values(sql, INSERT.match(sql, start))
                # PostgreSQL arrays use backslash escaping inside double-quoted elements.
                quoted = ['"' + p.replace('\\', '\\\\').replace('"', '\\"') + '"' for p in retained]
                value = ('{' + ','.join(quoted) + '}').replace("'", "''")
                membership_edit = (*spans['project_ids'], "'" + value + "'::text[]")
                row = {**row, 'project_ids': retained}
        # SQL relationships and JSON declarations are authoritative. Prose
        # mentioning a case is not an ownership edge.
        if any(value in removed for value in strings(row)):
            edits.append((start, end, ''))
            if table == ('workspace', 'workspaces'):
                paths.add(row['path'])
            if table in {('resource_registry', 'repo_records'), ('resource_registry', 'discovery_descriptors')}:
                document = row['document_json']
                if isinstance(document, dict):
                    paths.update(v for k, v in document.items()
                                 if k in {'path', 'root', 'folder', 'workspace_path', 'canonical_checkout', 'canonical_root'}
                                 and isinstance(v, str))
            if table == ('workbenches', 'versions'):
                build = row.get('build')
                if isinstance(build, dict) and build.get('artifact_hash'):
                    paths.add('features:projection_applications/' + build['artifact_hash'])
        else:
            if membership_edit:
                edits.append(membership_edit)
            if table == ('workbenches', 'versions') and (row.get('build') or {}).get('artifact_hash'):
                retained_builds.add('features:projection_applications/' + row['build']['artifact_hash'])
    paths.difference_update(retained_builds)
    paths.add('projects:' + LENIA_PROJECT)
    # Each Lineage folder sits in its project's agents folder, or in the lineages area.
    for _, _, table, row in rows:
        if table == ('society', 'lineages') and row['lineage_id'] in removed:
            paths.add('projects:' + row['project_id'] + '/agents/' + row['lineage_id'] if row.get('project_id')
                      else 'lineages:' + row['lineage_id'])
    relative = set()
    for path in paths:
        area, separator, rest = path.partition(':')
        folder = manifest['files'].get(area) if separator else None
        if folder is not None:
            candidate = Path(folder) / rest
            if '..' in candidate.parts or candidate.is_absolute():
                raise ValueError('Unsafe case file path')
            relative.add(candidate.as_posix())
    fragments, previous = [], 0
    for start, end, replacement in edits:
        fragments.append(sql[previous:start])
        fragments.append(replacement)
        previous = end
    fragments.append(sql[previous:])
    return ''.join(fragments), removed, relative


def filter_manifest(value, removed):
    def excluded(item):
        candidates = item.values() if isinstance(item, dict) else [item]
        return any(isinstance(v, str) and (v in removed or any(part in removed for part in v.split('/')))
                   for v in candidates)
    if isinstance(value, list):
        return [filter_manifest(v, removed) for v in value
                if not excluded(v)]
    if isinstance(value, dict):
        return {k: filter_manifest(v, removed) for k, v in value.items() if k not in removed}
    return value


def plan(seed, manifest, *, include_examples):
    if include_examples:
        return manifest, None, set()
    if manifest.get('minimal_seed'):
        result = deepcopy(manifest)
        projects = result['minimal_seed']['projects']
        paths = {'data/projects/' + p['id'] for p in projects if p['optional']}
        result['minimal_seed']['projects'] = [p for p in projects if not p['optional']]
        return result, None, paths
    sql_path = seed / manifest['database']['path']
    sql, removed, paths = selection(sql_path.read_text(encoding='utf-8'), manifest)
    result = filter_manifest(manifest, removed)
    result['database']['sha256'] = hashlib.sha256(sql.encode('utf-8')).hexdigest()
    snapshot = json.dumps(result.get('selection_snapshot', {}), ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    result['selection_sha256'] = hashlib.sha256(snapshot.encode()).hexdigest()
    result['preset_cases'] = []
    return result, sql, paths
