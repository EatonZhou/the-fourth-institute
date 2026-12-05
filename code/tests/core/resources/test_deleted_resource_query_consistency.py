"""Project discovery across committed deletion and asynchronous index cleanup.

:module: resource.service
"""
import pytest

from management_common.directory.cleanup_store import get_directory_cleanup_store
from management_common.directory.dependencies import prepare_write
from management_common.state import deletions
from management_portal.resources.workspace.store import get_workspace_store
from management_portal.society_service.state_store import get_lineage_data_store
from tests.support.deleted_resource_query_consistency_test_support import (
    ACTOR, OTHER, OTHER_PROJECT, PROJECT, publish, query_owner,
)


def retire(rid):
    kind = rid.partition("_")[0]
    if kind == "workspace":
        store = get_workspace_store()
        with store.database.transaction() as conn:
            store.mark_deleted(rid, deleted_by=ACTOR, deleted_at="2026-09-12T14:00:00Z", connection=conn)
    else:
        # Leave the descriptor and index waiting for their cleanup task.
        state = get_lineage_data_store()
        with state.database.transaction() as conn:
            get_directory_cleanup_store().lock(conn)
            prepare_write(conn)
            deletions.record(conn, kind, rid, cause="fixture-retirement", deleted_by=ACTOR)
            assert conn.execute(f"DELETE FROM {kind}s WHERE {kind}_id=%s", (rid,)).rowcount == 1


@pytest.mark.parametrize("kind", ["resident", "lineage", "workspace"])
def test_domain_deletion_precedes_descriptor_publication(query_owner, kind):
    target = query_owner
    gone, first, second = [f"{kind}_03031850000{n}" for n in (1, 2, 3)]
    for rid, title in [(gone, "Lifecycle A"), (first, "Lifecycle B"), (second, "Lifecycle C")]:
        publish(target, rid, title)
    target.index.adapter_layer.refresh_now("collaboration", force=True)
    snapshot = target.store.internal_get(gone)
    retire(gone)

    for offset, expected in [(0, [first]), (1, [second]), (2, [])]:
        page = target.resource.query(q="Lifecycle", actor=ACTOR, resource_types=[kind],
                                     facets=["collaboration"], limit=1, offset=offset, include_attributes=True)
        assert page["total"] == 2
        assert [r["resource_id"] for r in page["resources"]] == expected
        assert all({"deleted_at", "status"}.isdisjoint(r["attributes"]) for r in page["resources"])
    suggestions = target.resource.suggest(q="Lifecycle", actor=ACTOR, resource_type=kind)
    assert {r["resource_id"] for r in suggestions["resources"]} == {first, second}
    for reader, project in [(ACTOR, OTHER_PROJECT), (OTHER, PROJECT)]:
        assert target.resource.query(actor=reader, projects=[project], statuses=["deleted"])["total"] == 0
    with pytest.raises(KeyError):
        target.resource.get(gone, actor=ACTOR)
    with pytest.raises(KeyError):
        target.descriptors.get(gone)
    assert target.store.internal_get(gone) == snapshot


def test_index_only_and_other_resource_types_retain_existing_query_behavior(query_owner):
    from management_portal.resources.resource_index_records import resource_record

    resident, concept = "resident_030318500031", "concept_030318500032"
    records = [
        resource_record(resource_id=resident, resource_type="resident", title="Index only", adapter="fixture",
                        attributes={"project_ids": [PROJECT]}, facets=["collaboration"]),
        resource_record(resource_id=concept, resource_type="concept", title="Knowledge", adapter="fixture",
                        attributes={"project_ids": [PROJECT], "status": "published"}, facets=["knowledge"]),
    ]
    query_owner.store.publish_snapshot("fixture", records, {})
    for rid, filters in ((resident, {"resource_types": ["resident"]}),
                         (concept, {"facets": ["knowledge"], "statuses": ["published"]})):
        page = query_owner.resource.query(q="03031850003", actor=ACTOR, **filters)
        assert [r["resource_id"] for r in page["resources"]] == [rid]


def test_missing_workspace_is_filtered_with_a_deletion_record_of_another_kind(query_owner):
    from management_portal.resources.resource_index_records import resource_record

    missing, live = "workspace_030318500041", "workspace_030318500042"
    publish(query_owner, live, "Window B")
    query_owner.index.adapter_layer.refresh_now("collaboration", force=True)
    row = resource_record(resource_id=missing, resource_type="workspace", title="Window A",
                          adapter="fixture", facets=["collaboration"])
    query_owner.store.publish_snapshot("fixture", [row], {})
    with get_workspace_store().database.transaction() as conn:
        deletions.record(conn, "project", live, cause="other-kind", deleted_by=ACTOR)
    page = query_owner.resource.query(q="Window", actor=ACTOR, resource_types=["workspace"], limit=1)
    assert page["total"] == 1
    assert [r["resource_id"] for r in page["resources"]] == [live]
    assert [r["resource_id"] for r in query_owner.resource.suggest(
        q="Window", actor=ACTOR, resource_type="workspace", limit=1
    )["resources"]] == [live]


@pytest.mark.parametrize("kind", ["resident", "lineage"])
def test_society_event_replay_against_canonical_record_and_retirement(query_owner, kind):
    from management_portal.society_service.errors import ResourceProjectionConflict
    from tests.support.canonical_domain_fixture import canonical_projection

    rid = f"{kind}_030318500051"
    event = canonical_projection(rid, title="Original", updated_at="2026-10-05T00:00:00Z")
    doc = event["descriptor"]
    assert {"status", "deleted_at"}.isdisjoint(doc)
    assert {"status", "deleted_at"}.isdisjoint(doc["attributes"])
    service = query_owner.resource
    first = service.sync_collaboration_resources([event], domain_identity="society-service")
    assert service.sync_collaboration_resources([event], domain_identity="society-service") == first
    newer = canonical_projection(rid, title="Replacement", updated_at="2026-10-06T00:00:00Z")
    service.sync_collaboration_resources([newer], domain_identity="society-service")
    with pytest.raises(ResourceProjectionConflict):
        service.sync_collaboration_resources([event], domain_identity="society-service")
    assert query_owner.descriptors.get(rid)["title"] == "Replacement"
    retire(rid)
    with pytest.raises((ResourceProjectionConflict, PermissionError)):
        service.sync_collaboration_resources([newer], domain_identity="society-service")
    with pytest.raises(KeyError):
        query_owner.descriptors.get(rid)


def test_conflicting_versions_in_resident_bundle_cannot_publish_a_mixed_event(query_owner, monkeypatch):
    from management_portal.society_service import resource_client
    from management_portal.society_service.errors import ResourceProjectionConflict
    from tests.support.canonical_domain_fixture import canonical_projection

    rid = 'resident_030318500052'
    canonical_projection(rid)
    record = get_lineage_data_store().resident_record(rid)
    monkeypatch.setattr(resource_client, 'get_resource_service', lambda: query_owner.resource)
    assert resource_client.sync_resident_resource_bundles([record, record]) == 2
    before = query_owner.descriptors.get(rid)
    with pytest.raises(ResourceProjectionConflict, match='Conflicting Resident snapshots'):
        resource_client.sync_resident_resource_bundles([record, {**record, 'title': 'Different'}])
    assert query_owner.descriptors.get(rid) == before
