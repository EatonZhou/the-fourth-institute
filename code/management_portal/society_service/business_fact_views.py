"""Read copies of canonical domain facts, from the domain owner; the permission system answers who may act on them."""
from __future__ import annotations
import copy
from management_portal.resources.deleted_identity_boundary import deleted_resource_keys
from .errors import ResourceProjectionConflict
from ..identity import resource_ids as identity_contract

# Query owners must preserve these candidates until current domain facts
# have been applied. Extend this contract with every new projection type.
PROJECTED_RESOURCE_TYPES = frozenset({'resident', 'lineage', 'workspace', 'family'})


def canonical_view(record, *, resource_id, actor=''):
    identity_contract.validate_id(resource_id, 'resident' if resource_id.startswith('resident_') else 'lineage')
    id_field = 'resident_id' if resource_id.startswith('resident_') else 'lineage_id'
    if record.get(id_field) != resource_id:
        raise ValueError('Canonical record and resource identity must match')
    return copy.deepcopy(dict(record))


def canonical_views(records, *, id_field, actor=''):
    return [canonical_view(record, resource_id=record[id_field], actor=actor) for record in records]


def read_records(resource_ids, *, state=None):
    """Read canonical authority once, never recurse through ResourceService."""
    from .state_store import get_lineage_data_store
    state = state or get_lineage_data_store()
    ids = sorted(set(resource_ids))
    result = {}
    with state.database.snapshot():
        result.update({row['resident_id']: row for row in state.residents_by_id(
            [rid for rid in ids if rid.startswith('resident_')])})
        for rid in ids:
            if rid.startswith('lineage_'):
                try:
                    result[rid] = state.lineage_definition(rid)
                except KeyError:
                    pass
        family_ids = [rid for rid in ids if rid.startswith('family_')]
        if family_ids:
            from .family import storage as family_storage
            with state.database.snapshot() as connection:
                for record in family_storage.resource_records(connection, resource_ids=family_ids):
                    result[record['resource_id']] = record
    return result


def live_resources(records):
    """Filter one candidate batch against the resource owner’s deletion records."""
    items = list(records)
    keys = {(item['resource_type'], item['resource_id']) for item in items}
    retired = deleted_resource_keys(keys)
    return [item for item in items if (item['resource_type'], item['resource_id']) not in retired]


def project_resources(records):
    """Omit retired identities and refresh Family relationships in one page."""
    items = live_resources(records)
    family_ids = {item['resource_id'] for item in items if item['resource_type'] == 'family'}
    families = read_records(family_ids) if family_ids else {}
    from .resource_client import _family_resource_projection
    from management_portal.resources.collaboration_registry import descriptor_resource_record
    result = []
    for item in items:
        rid = item['resource_id']
        if item.get('resource_type') == 'family':
            if rid not in families:
                continue
            projection = _family_resource_projection(families[rid])
            item = {**item, **descriptor_resource_record(projection['descriptor'])}
        result.append(item)
    return result


from contextlib import contextmanager


@contextmanager
def _projection_conflicts():
    from psycopg.errors import LockNotAvailable
    try:
        yield
    except LockNotAvailable as exc:
        raise ResourceProjectionConflict('Canonical domain projection is busy') from exc


@contextmanager
def projection_transaction(prepared, registry):
    """Canonical lifecycle and descriptor commit share one physical transaction."""
    from .state_store import get_lineage_data_store
    active = [descriptor for descriptor in prepared
              if descriptor['resource_id'].startswith(('resident_', 'lineage_', 'family_'))]
    if not active:
        yield None
        return
    state = get_lineage_data_store()
    if state.database.dsn != registry.database.dsn:
        raise ValueError('Domain projection requires the same physical Portal database')
    with _projection_conflicts(), state.database.transaction() as connection:
        resident_ids = sorted({item['resource_id'] for item in active
                               if item['resource_id'].startswith('resident_')})
        lineage_ids = {item['resource_id'] for item in active
                       if item['resource_id'].startswith('lineage_')}
        family_ids = sorted({item['resource_id'] for item in active if item['resource_id'].startswith('family_')})
        families = connection.execute(
            'SELECT resource_id,lineage_id FROM families WHERE resource_id=ANY(%s) '
            ' ORDER BY resource_id FOR SHARE NOWAIT', (family_ids,),
        ).fetchall() if family_ids else []
        if len(families) != len(family_ids):
            raise ResourceProjectionConflict('Stale canonical domain projection: missing Family')
        lineage_ids.update(row['lineage_id'] for row in families)
        # Canonical writers fence identity/configuration at the Resident row
        # and graph membership at the Lineage row. Lock just these identities,
        # including current parents whose metadata determines Resident attrs.
        # NOWAIT avoids a lock-order cycle with graph/move/deletion writers;
        # unrelated Lineages and runtime progress remain independent.
        residents = connection.execute(
            'SELECT resident_id FROM residents WHERE resident_id=ANY(%s) '
            ' ORDER BY resident_id FOR SHARE NOWAIT',
            (resident_ids,),
        ).fetchall()
        if len(residents) != len(resident_ids):
            raise ResourceProjectionConflict('Stale canonical domain projection: missing Resident')
        homes = connection.execute(
            'SELECT lineage_id FROM lineage_nodes WHERE node_id=ANY(%s) '
            'ORDER BY node_id FOR SHARE NOWAIT', (resident_ids,),
        ).fetchall()
        lineage_ids.update(row['lineage_id'] for row in homes)
        lineages = connection.execute(
            'SELECT lineage_id FROM lineages WHERE lineage_id=ANY(%s) '
            ' ORDER BY lineage_id FOR SHARE NOWAIT',
            (sorted(lineage_ids),),
        ).fetchall()
        if len(lineages) != len(lineage_ids):
            raise ResourceProjectionConflict('Stale canonical domain projection: missing Lineage')
        # Workspace deletion removes bindings directly in its own domain
        # transaction. Fence those existing relationships too; new bindings
        # are created through the locked Resident identity owner.
        connection.execute(
            'SELECT resident_id FROM resident_workspace_bindings '
            'WHERE resident_id=ANY(%s) ORDER BY resident_id,workspace_id '
            'FOR SHARE NOWAIT', (resident_ids,),
        ).fetchall()
        yield connection


def _current_domain_relations(descriptor, current):
    """Replace owned relationships, including relationships that disappeared."""
    owned = ({'lineage', 'source', 'workspace'} if descriptor['resource_id'].startswith('resident_')
             else {'lineage', 'member', 'facade', 'steward', 'router'} if descriptor['resource_id'].startswith('family_')
             else {'member'})
    return [*[relation for relation in current['relations'] if relation['kind'] not in owned],
            *descriptor['relations']]


def live_projection(descriptor, writer, store):
    """Interpret an old committed payload against current canonical metadata."""
    from . import resource_client
    rid = descriptor['resource_id']
    canonical = read_records([rid]).get(rid)
    if canonical is None:
        raise ResourceProjectionConflict('Stale canonical domain projection: ' + rid)
    projector = (resource_client._resident_resource_projection if rid.startswith('resident_')
                 else resource_client._family_resource_projection if rid.startswith('family_')
                 else resource_client._lineage_resource_projection)
    generated = projector(canonical)['descriptor']
    expected = store.normalize(generated)
    if rid.startswith('resident_'):
        hierarchy = expected['attributes'].get('principal_hierarchy') or {}
        supplied = descriptor['attributes'].get('principal_hierarchy')
        if 'level' in hierarchy and isinstance(supplied, dict):
            # Level follows the current home and leader. A membership commit
            # can change it after the Resident's publication intent is written.
            # Category and scopes remain authored facts checked below.
            descriptor = {**descriptor, 'attributes': {**descriptor['attributes'],
                'principal_hierarchy': {**supplied, 'level': hierarchy['level']}}}
    # Compare owner fields with the locked canonical record before accepting a replay.
    for field in ('title', 'summary', 'project_ids', 'relations', 'created_at', 'updated_at'):
        if descriptor[field] != expected[field]:
            raise ResourceProjectionConflict('Stale canonical domain projection: ' + rid)
    if any(descriptor['attributes'].get(key) != value for key, value in expected['attributes'].items()):
        raise ResourceProjectionConflict('Stale canonical domain projection: ' + rid)
    current = writer.get(rid.split('_', 1)[0], rid)
    if current is None:
        return descriptor
    current = store.normalize(current)
    from datetime import datetime
    instant = lambda value: datetime.fromisoformat(value.replace('Z', '+00:00'))
    # An exact event can retry after an independent descriptor edit.
    source = writer.get('domain_live_sources', rid)
    if source == descriptor:
        return {**current, 'relations': _current_domain_relations(descriptor, current)}
    if instant(current['updated_at']) > instant(descriptor['updated_at']):
        raise ResourceProjectionConflict('Stale canonical domain projection: ' + rid)
    # Keep independently authored attributes on a newer canonical publication.
    return {**descriptor, 'attributes': {**current['attributes'], **descriptor['attributes']},
            'relations': _current_domain_relations(descriptor, current)}


def rename_project_projections(connection, old_id, new_id, *, apply):
    """Refresh only Project links in existing live discovery descriptors.

    RenameProject already changed canonical Lineage ownership in this physical
    transaction. Resource reads these projections by revision; leave authored
    presentation fields, deleted descriptors and original source-event receipts
    intact. The normal projection fence prevents stale identity publications.
    """
    from .principal_hierarchy import renamed_project_assignment
    from management_portal.resources.service_collaboration import rewrite_project_links
    from . import resource_client

    projectors = {'resident': resource_client._resident_resource_projection,
                  'lineage': resource_client._lineage_resource_projection,
                  'family': resource_client._family_resource_projection}

    def changed_scope(descriptor):
        scope = descriptor.get('attributes', {}).get('principal_hierarchy')
        return renamed_project_assignment(scope, old_id, new_id) != scope

    def canonical_links(candidates):
        canonical = read_records([row['resource_id'] for row in candidates])
        for before in candidates:
            rid = before['resource_id']
            current = canonical.get(rid)
            if current is None:
                raise ResourceProjectionConflict('Project rename requires current identity: ' + rid)
            if not apply and current.get('project_id') == old_id:
                current = {**current, 'project_id': new_id}
            if not apply and current.get('principal_hierarchy'):
                current = {**current, 'principal_hierarchy': renamed_project_assignment(
                    current['principal_hierarchy'], old_id, new_id)}
            expected = projectors[rid.split('_', 1)[0]](current)['descriptor']
            yield before, expected['project_ids'], (
                expected['attributes']['principal_hierarchy']['scope_ids'] if changed_scope(before) else None)

    return rewrite_project_links(connection, old_id, apply=apply, changed_scope=changed_scope,
                                 canonical_links=canonical_links)
