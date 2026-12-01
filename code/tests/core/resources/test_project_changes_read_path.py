"""ListProjects reads current project ownership and visible change times.

:module: resource.service
"""
import json
from collections import Counter
from types import SimpleNamespace

import pytest

from management_portal import permission_system
from management_portal.permission_system import personal_ama
from management_portal.resources import service_index
from management_portal.resources.resource_index_records import resource_record
from management_portal.resources.service import ResourceService
from management_portal.society_service import business_fact_views
from management_portal.society_service.shared.resource_index_store import IndexStore


def record(kind, number, projects, moment):
    row = resource_record(resource_id=f'{kind}_{number:012x}', resource_type=kind,
                          title=kind, adapter='sample', attributes={'project_ids': projects})
    row['source']['modified_at'] = moment  # Also exercise stored records with an empty timestamp.
    return row


@pytest.mark.parametrize('case', ['active', 'empty', 'denied'])
def test_list_projects_work_and_visibility(monkeypatch, record_property, case):
    store = IndexStore()
    # All dates intentionally tie except the newest three, which are private,
    # deleted and denied respectively. The first readable row belongs to both projects.
    older = '2026-01-01'
    winner = '2026-02-01'
    rows = [record('resident', i, ['former'], older) for i in range(2048)]
    rows += [record('resident', i, ['former'], date) for i, date in
             [(2048, winner), (2049, '2026-03-01'), (2050, '2026-04-01'), (2051, '2026-05-01')]]
    store.publish_snapshot('sample', rows, {})
    counts = Counter()
    refused, deleted, private = [row['resource_id'] for row in rows[-3:]]
    memberships = ['active', 'shared']

    def attributes(records):
        result = {}
        for row in records:
            counts['descriptor_rows'] += 1
            result[row['resource_id']] = {'project_ids': memberships,
                                          'personal_owner_id': 'bob' if row['resource_id'] == private else ''}
        return result

    def lifecycle(records):
        counts['lifecycle_rows'] += len(records)
        return {deleted: {'deleted_at': '2026-06-01'}}

    def permitted(actor, instruction, parameter, ids, **kwargs):
        assert (actor, instruction, parameter) == ('alice', 'ResolveResource', 'address')
        for identifier in ids:
            counts['permission_rows'] += 1
            assert identifier not in {private, deleted}
            yield identifier, case != 'denied' and identifier != refused

    def hidden(actor, owners):
        assert actor == 'alice'
        return {rid for rid, owner in owners.items() if owner != actor}

    service = SimpleNamespace(_index=lambda: store, _collaboration=SimpleNamespace(attributes_for_records=attributes))
    service._collaboration_descriptors = lambda records: service_index.collaboration_descriptors(service, records)
    monkeypatch.setattr(business_fact_views, '_lifecycle_facts', lifecycle)
    monkeypatch.setattr(personal_ama, 'hidden', hidden)
    monkeypatch.setattr(permission_system, 'permitted', permitted)
    projects = ['active', 'shared']
    if case == 'empty':
        projects.append('absent')
    got = ResourceService.project_changes(service, projects, actor='alice')
    assert got == ({} if case == 'denied' else {'active': winner, 'shared': winner})
    record_property('work', json.dumps(dict(counts), sort_keys=True))
    if case == 'active':
        assert 0 < counts['descriptor_rows'] < len(rows)
        assert counts['lifecycle_rows'] == counts['descriptor_rows']
    else:
        assert counts['descriptor_rows'] == counts['lifecycle_rows'] == len(rows)
    if case == 'denied':
        assert counts['permission_rows'] == len(rows) - 2
    else:
        assert counts['permission_rows'] < len(rows) // 2
    memberships[:] = ['moved']
    assert ResourceService.project_changes(service, ['active'], actor='alice') == {}


def test_canonical_family_can_change_time_and_project_without_index_write(monkeypatch):
    store = IndexStore()
    family = record('family', 1, ['old'], '')
    skills = [record('skill', i, ['now'], '2026-05-01') for i in range(600)]
    store.publish_snapshot('sample', [*skills, family], {})
    current = {'resource_id': family['resource_id'], 'family_id': 'fbi_000000000001',
               'lineage_id': 'lineage_000000000001', 'title': 'Current family',
               'project_id': 'now', 'updated_at': '2026-06-01'}
    monkeypatch.setattr(business_fact_views, 'read_records', lambda ids: {family['resource_id']: current})
    monkeypatch.setattr(permission_system, 'permitted', lambda actor, op, arg, ids: ((rid, True) for rid in ids))
    assert store.project_changes(['now', 'old'], actor='alice') == {'now': '2026-06-01'}
    current['updated_at'] = '2026-01-01'
    assert store.project_changes(['now'], actor='alice') == {'now': '2026-05-01'}
    current.update(project_id='new', deleted_at='2026-07-01')
    assert store.project_changes(['now', 'new'], actor='alice') == {'now': '2026-05-01'}


def test_later_project_batch_and_permission_changes(monkeypatch):
    from management_portal.society_service.shared import resource_index_store

    monkeypatch.setattr(resource_index_store, 'PROJECT_CHANGE_BATCH_SIZE', 2)
    store = IndexStore()
    rows = [record('skill', i, projects, moment) for i, (projects, moment) in enumerate([
        (['a'], '08'), (['a'], '07'), (['a', 'b'], '06'),
        (['b'], '05'), (['b'], '05'), (['c'], ''),
    ])]
    store.publish_snapshot('sample', list(reversed(rows)), {})
    denied = {rows[2]['resource_id']}

    def permitted(actor, op, parameter, ids):
        return ((rid, rid not in denied) for rid in ids)

    monkeypatch.setattr(permission_system, 'permitted', permitted)
    assert store.project_changes(['a', 'b', 'c'], actor='alice') == {'a': '08', 'b': '05'}
    denied.clear()
    assert store.project_changes(['a', 'b', 'c'], actor='alice') == {'a': '08', 'b': '06'}


def test_custom_projector_can_replace_source_times(monkeypatch):
    store = IndexStore()
    rows = [record('skill', n, ['old'], str(n)) for n in range(400)]
    store.publish_snapshot('sample', rows, {})
    seen = []

    def projector(batch):
        seen.append(len(batch))
        return [{**row, 'source': {'modified_at': 'z' if row['resource_id'] == rows[0]['resource_id'] else 'a'},
                 'attributes': {'project_ids': ['new']}} for row in batch]

    monkeypatch.setattr(permission_system, 'permitted', lambda actor, op, arg, ids: ((rid, True) for rid in ids))
    assert store.project_changes(['new'], actor='alice', records_projector=projector) == {'new': 'z'}
    assert seen == [len(rows)]


def test_stored_collaboration_move_and_personal_owner(isolated_portal_case):
    from management_portal.resources.collaboration_registry import CollaborationDescriptorStore

    with isolated_portal_case():
        store = IndexStore()
        resident = record('resident', 27, ['before'], '2026-05-01')
        store.publish_snapshot('sample', [resident], {})
        descriptors = CollaborationDescriptorStore()
        service = ResourceService(index_provider=store, collaboration_store=descriptors)
        descriptor = {'resource_id': resident['resource_id'], 'title': 'test',
                      'attributes': {'personal_owner_id': 'alice'}, 'project_ids': ['after']}
        descriptors.put_with_change(descriptor)
        projects = ['before', 'after', 'moved']
        assert service.project_changes(projects, actor='bob') == {}
        assert service.project_changes(projects, actor='alice') == {'after': '2026-05-01'}
        descriptors.put_with_change({**descriptor, 'project_ids': ['moved']})
        assert service.project_changes(projects, actor='alice') == {'moved': '2026-05-01'}
        descriptors.put_with_change({**descriptor, 'status': 'deleted', 'deleted_at': '2026-06-01'})
        assert service.project_changes(projects, actor='alice') == {}
