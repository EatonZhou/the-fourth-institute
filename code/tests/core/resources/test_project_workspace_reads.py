"""Workspace owner reads on the ListProjects change-time path.

:module: resource.service
"""
from collections import Counter
import json
from types import SimpleNamespace

from management_portal.resources import isa
from management_portal.resources.resource_index_records import resource_record
from management_portal.resources.service import ResourceService
from management_portal.resources.workspace.store import get_workspace_store
from management_portal.society_service.shared.resource_index_store import IndexStore


def workspace_record(n, moment):
    return resource_record(resource_id=f'workspace_{n:012x}', resource_type='workspace',
                           title='Workspace', adapter='sample', modified_at=moment,
                           attributes={'project_ids': ['Example'], 'status': 'active'})


def test_workspace_owner_reads_and_historical_fallback(isolated_portal_case, monkeypatch, record_property):
    with isolated_portal_case() as root:
        store = IndexStore()
        service = ResourceService(index_provider=store)
        owner = get_workspace_store()
        # A stale index-only row must not outrank the live project. Force a second query batch.
        registered = [workspace_record(i, '2026-05-10') for i in range(270)]
        member = workspace_record(274, '2026-04-01')
        registered.append(member)
        legacy = workspace_record(275, '2026-06-01')
        descriptor = owner.descriptor
        def membership(row):
            current = descriptor(row)
            if row['workspace_id'] == member['resource_id']:
                current['project_ids'] = ['Example']
            return current
        monkeypatch.setattr(owner, 'descriptor', membership)
        with owner.database.transaction() as connection:
            for row in registered:
                rid = row['resource_id']
                owner.ensure(rid, str(root / rid), connection=connection)
            owner.mark_deleted(registered[0]['resource_id'], deleted_at='2026-06-01',
                               deleted_by='test', connection=connection)
        project = resource_record(resource_id='Example', resource_type='project', title='Example',
                                  adapter='sample', modified_at='2026-03-01')
        store.publish_snapshot('sample', [project, *registered, legacy], {})
        monkeypatch.setattr(isa, '_service', lambda: service)
        monkeypatch.setattr(service, 'projection_state', lambda adapter: {'project_ids': ['Example']})
        monkeypatch.setattr(isa, 'society', lambda: SimpleNamespace(project_teams=lambda ids, actor: {}))
        calls = Counter()
        rows = owner.rows
        def counted(ids, *args, **kwargs):
            calls['rows'] += 1
            return rows(ids, *args, **kwargs)

        monkeypatch.setattr(owner, 'rows', counted)
        response = isa.list_projects(SimpleNamespace(caller='alice'))
        assert [(r['project_id'], r['last_changed_at']) for r in response['projects']] == [('Example', '2026-04-01')]
        record_property('workspace_owner_batch_reads', json.dumps(calls, sort_keys=True))
        assert calls == {'rows': 2}
        # A custom descriptor must still be corrected by the authoritative
        # tombstone, even if it tries to resurrect the newest indexed Workspace.
        def custom(rows):
            return [{**r, 'attributes': {'project_ids': ['custom'], 'status': 'active'}}
                    for r in rows if r['resource_id'] in {registered[0]['resource_id'], member['resource_id']}]

        from management_portal.society_service import business_fact_views
        from unittest.mock import Mock
        lookup = Mock(wraps=business_fact_views.deleted_resource_keys)
        monkeypatch.setattr(business_fact_views, 'deleted_resource_keys', lookup)
        assert store.project_changes(['custom'], actor='alice', records_projector=custom) == {'custom': '2026-04-01'}
        lookup.assert_called_once()
        assert ('workspace', registered[0]['resource_id']) in lookup.call_args.args[0]


def test_missing_workspace_keeps_ama_filter_and_checks_revocation(isolated_portal_case, monkeypatch):
    from management_portal.permission_system.facts import Fact
    from management_portal.society_service.lineage import access_policy
    from tests.support.permission_test_support import enable

    with isolated_portal_case() as root:
        store = IndexStore()
        service = ResourceService(index_provider=store)
        public = workspace_record(10, '2026-05-01')
        personal = workspace_record(11, '2026-05-02')
        personal['attributes']['path'] = str(root / 'personal' / 'workspace')
        store.publish_snapshot('sample', [public, personal], {})
        monkeypatch.setattr(access_policy, 'personal_folders', lambda: [
            (str(root / 'personal'), 'lineage_000000000001', 'alice'),
        ])
        permissions = enable(monkeypatch)
        permissions.users('alice', 'bob', category='intern')
        permissions.place(*(Fact('workspace', r['resource_id']) for r in (public, personal)))
        from copy import deepcopy
        from tests.support.permission_test_support import ACTIVE_COPY
        rules = deepcopy(permissions.implementation.schemes.get(ACTIVE_COPY)['rules'])
        rules['entries'] = [row for row in rules['entries'] if row.get('id') != 'everyone_reads']
        permissions.implementation.manage('UpdatePermissionScheme', {'scheme_id': ACTIVE_COPY, 'rules': rules},
                                          actor='portal', collect_facts=lambda: [])
        permissions.place(*(Fact('workspace', r['resource_id']) for r in (public, personal)))
        grant = permissions.grant('bob', public['resource_id'], '@read')
        permissions.grant('bob', personal['resource_id'], '@read')
        permissions.grant('alice', personal['resource_id'], '@read')
        assert service.project_changes(['Example'], actor='bob') == {}
        assert service.project_changes(['Example'], actor='alice') == {}
        owner = get_workspace_store()
        for row, parent in ((public, root), (personal, root / 'personal')):
            owner.ensure(row['resource_id'], str(parent / 'workspace'))
        descriptor = owner.descriptor
        monkeypatch.setattr(owner, 'descriptor', lambda row: {**descriptor(row), 'project_ids': ['Example']})
        assert service.project_changes(['Example'], actor='bob') == {'Example': '2026-05-01'}
        assert service.project_changes(['Example'], actor='alice') == {'Example': '2026-05-02'}
        with permissions.store.transaction() as connection:
            permissions.store.delete(connection, where='entry_id=%s', parameters=(grant.entry_id,))
        assert service.project_changes(['Example'], actor='bob') == {}


def test_owner_descriptor_membership_and_deletion_record_from_same_row(isolated_portal_case, monkeypatch):
    with isolated_portal_case() as root:
        store = IndexStore()
        service = ResourceService(index_provider=store)
        owner = get_workspace_store()
        row = workspace_record(61, '2026-03-01')
        rid = row['resource_id']
        owner.ensure(rid, str(root / rid))
        store.publish_snapshot('sample', [row], {})
        # Exercise a nonempty owner membership without changing the product
        # Workspace descriptor, which currently publishes an empty project list.
        descriptor = owner.descriptor
        monkeypatch.setattr(owner, 'descriptor', lambda stored: {**descriptor(stored), 'project_ids': ['Now']})
        assert service.project_changes(['Example', 'Now'], actor='alice') == {'Now': '2026-03-01'}
        with owner.database.transaction() as connection:
            owner.mark_deleted(rid, deleted_at='2026-06-01', deleted_by='test', connection=connection)
        assert service.project_changes(['Example', 'Now'], actor='alice') == {}
        class CustomDescriptors:
            def attributes_for_records(self, rows):
                return {r['resource_id']: {'project_ids': ['Custom'], 'status': 'active'} for r in rows}

        # A custom projector can change membership but cannot clear the actual tombstone.
        injected = ResourceService(index_provider=store, collaboration_store=CustomDescriptors())
        live = workspace_record(62, '2026-02-01')
        store.publish_snapshot('sample', [row, live], {})
        assert injected.project_changes(['Custom'], actor='alice') == {'Custom': '2026-02-01'}
