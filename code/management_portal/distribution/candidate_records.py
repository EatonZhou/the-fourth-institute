"""Current lifecycle facts for release discovery, without publication ACLs.

All reads use the caller's readonly database snapshot. Index presence alone is
not authority for a domain object; no index repair or source mutation occurs.
"""
from pathlib import Path
from management_common.json_columns import json_value

from management_portal.permission_system.facts import live


_HEADS = {'article': 'article_registration_records', 'report': 'report_records'}


def _documents(source, collection, table, ids):
    if not ids:
        return {}
    return {row['document_id']: json_value(row['document_json'])
            for row in source.rows('resource_registry', table, predicates={'document_id': ids})
            if row['collection'] == collection}


def _selectable_heads(source, records):
    heads = {}
    for kind, table in _HEADS.items():
        ids = {rid for rid, record in records.items() if record.get('resource_type') == kind}
        documents = _documents(source, kind, table, ids)
        heads.update(documents)
    return heads


def current_records(source, records):
    if not records:
        return {}
    ids = set(records)
    deleted = {(r['kind'], r['resource_id']) for r in source.rows('resource_registry', 'deleted_identities',
                                                   predicates={'resource_id': ids})}
    descriptors = {}
    heads = _selectable_heads(source, records)
    has_projects = any(r.get('resource_type') == 'project' for r in records.values())
    project_list = _documents(source, 'project_registry', 'project_registration_records',
                              {'projects'} if has_projects else set())
    projects = {p['id']: p for p in project_list.get('projects', {}).get('projects', [])}
    for row in source.rows('resource_registry', 'content_directory_records', predicates={'document_id': ids}):
        descriptors[row['document_id']] = json_value(row['document_json'])
    for row in source.rows('resource_registry','repo_records',predicates={'document_id': ids}):
        descriptors[row['document_id']]=json_value(row['document_json'])
    for row in source.rows('resource_registry','discovery_descriptors',predicates={'document_id': ids}):
        descriptors[row['document_id']]=json_value(row['document_json'])
    # These are the same typed authority rows used by the native domain owners.
    authorities = {'lineage': ('society', 'lineages', 'lineage_id'),
                   'resident': ('society', 'residents', 'resident_id'),
                   'family': ('society', 'families', 'resource_id'),
                   'workspace': ('workspace', 'workspaces', 'workspace_id'),
                   'workbench': ('workbenches', 'apps', 'id'),
                   'tool': ('resource_registry', 'tool_records', 'resource_id')}
    canonical = {}
    for kind, (schema, table, key) in authorities.items():
        selected = {rid for rid, record in records.items() if record.get('resource_type') == kind}
        if selected:
            canonical[kind] = {row[key]: row for row in source.rows(schema, table, predicates={key: selected})}
    result = {}
    for rid, record in records.items():
        kind = record.get('resource_type')
        if (kind, rid) in deleted or not live(record):
            continue
        if kind in _HEADS and (rid not in heads or not live(heads[rid])):
            continue
        descriptor = descriptors.get(rid)
        if descriptor is not None and not live(descriptor):
            continue
        if kind == 'project' and (rid not in projects or not live(projects[rid])):
            continue
        if kind in authorities:
            row = canonical[kind].get(rid)
            if row is None or not live(row):
                continue
        else:
            # File-backed resources cease to exist when their registered root
            # disappears; no directory/title guessing or filesystem scan.
            path = record.get('source', {}).get('path')
            if kind == 'repo':
                path = record.get('attributes', {}).get('canonical_checkout') or path
            if path and not Path(path).exists():
                continue
        result[rid] = record
    return result
