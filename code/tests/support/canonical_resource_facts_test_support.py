"""Shared test fixtures for canonical resource facts."""

from types import SimpleNamespace
import pytest
from management_portal.society_service import resource_client, state_store
from management_portal.society_service.lineage.catalog import LineageCatalog
from management_portal.society_service.resident.catalog import ResidentCatalog
from tests.support.domain_tombstone_and_restore_test_support import R, L, T1
from tests.support.lineage_catalog_test_support import _record, _lineage_definition


@pytest.fixture
def canonical(tmp_path, monkeypatch):
    state = state_store.LineageDataStore()
    monkeypatch.setattr(state_store, 'get_lineage_data_store', lambda: state)
    lineages = LineageCatalog(state)
    residents = ResidentCatalog(tmp_path, state)
    lineages.upsert(_lineage_definition(lineage_id=L, title='Lineage', updated_at=T1))
    residents.upsert({**_record(R, lineage_id=L), 'updated_at': T1, 'title': 'Resident'})
    return SimpleNamespace(state=state, lineages=lineages, residents=residents)


def payload(canonical, kind):
    return (resource_client._resident_resource_projection(canonical.residents.get(R)) if kind == 'resident'
            else resource_client._lineage_resource_projection(canonical.lineages.get(L)))
