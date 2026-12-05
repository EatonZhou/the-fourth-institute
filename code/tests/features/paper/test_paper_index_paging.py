"""Bounded Paper SQL reads use the existing PostgreSQL projection and personal favorites.

:module: workflow.paper
"""
import hashlib
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path
import json
import urllib.request
from unittest import mock

import pytest

from management_portal.web import http_auth; from management_portal.features.paper import http as http_paper, library as paper_library, recent as paper_recent, search as paper_search; from management_portal.identity import presentation_store
from management_portal.society_service.shared.resource_index_store import IndexStore
from management_portal.resources.resource_index_records import ChangeSet, resource_record
from tests.support.resource_error_contract_test_support import resource_connection
from tests.support.resource_portal_routes_test_support import _server


def seed(store, count=60):
    records = [resource_record(
        resource_id=f"paper_{index:012x}", resource_type="paper", title=f"Title {index % 3}",
        adapter="paper", summary=f"Abstract {index}",
        attributes={"year": "2026" if index % 2 else "2025", "venue": "期刊" if index % 3 else "A",
                    "has_analysis": bool(index % 2), "has_pdf": False, "has_summary": False},
    ) for index in range(count)]
    store.apply(ChangeSet(adapter="paper", upserts=tuple(records)))
    return records


def test_sql_filters_pages_and_explicit_ids(monkeypatch):
    store = IndexStore()
    records = seed(store)
    batches = []
    def readable(items, actor):
        batches.append(len(items))
        return [int(item["resource_id"].split("_")[1], 16) % 5 != 0 for item in items]
    monkeypatch.setattr('management_portal.society_service.shared.resource_index_store.readable_flags', readable)
    for filters in ({}, {"year": "2026"}, {"analysis": "missing"},
                    {"year": "2025", "analysis": "ready"},
                    {"ids": [records[1]["resource_id"], records[7]["resource_id"], "paper_ffffffffffff"]}):
        expected = [r for r in records if
                    (not filters.get("year") or r["attributes"]["year"] == filters["year"]) and
                    (not filters.get("analysis") or r["attributes"]["has_analysis"] == (filters["analysis"] == "ready")) and
                    ("ids" not in filters or r["resource_id"] in filters["ids"]) and
                    int(r["resource_id"].split("_")[1], 16) % 5 != 0]
        expected.sort(key=lambda r: (r["attributes"]["year"], r["attributes"]["venue"], r["title"], r["resource_id"]), reverse=True)
        actual = []
        for offset in range(0, len(expected) + 1, 7):
            result = store.query(resource_types=["paper"], paper_rows=filters, actor="alice", offset=offset, limit=7)
            actual.extend(r["resource_id"] for r in result["resources"])
        assert actual == [r["resource_id"] for r in expected]
    assert max(batches) <= 7
    assert store.query(resource_types=["paper"], paper_rows={"ids": []}) == {"resources": []}


def test_library_favorites_are_personal_and_read_access_precedes_offset(monkeypatch):
    store = IndexStore()
    records = seed(store)
    alice_ids = [r["resource_id"] for r in records[:4]]
    bob_ids = [r["resource_id"] for r in records[4:8]]
    for actor, identifiers in (("alice", alice_ids), ("bob", bob_ids)):
        for identifier in identifiers:
            presentation_store.set_favorite(actor, "paper", identifier, True)
    monkeypatch.setattr(paper_search, "get_resource_service", lambda: store)
    monkeypatch.setattr('management_portal.society_service.shared.resource_index_store.readable_flags',
                        lambda items, actor: [r["resource_id"] != alice_ids[0] for r in items])
    with mock.patch.object(paper_library, "resource_index_papers", side_effect=AssertionError("full library")), \
         mock.patch('management_portal.features.paper.store._all_papers', side_effect=AssertionError("manifests")), \
         mock.patch('management_portal.features.paper.store.PaperStore.manifest_paths', side_effect=AssertionError("scan")):
        for actor, allowed in (("alice", set(alice_ids[1:])), ("bob", set(bob_ids))):
            params = {"compact": "1", "rows_only": "1", "favorite": "1", "limit": "2"}
            first = paper_library.list_library(params, actor=actor)["papers"]
            second = paper_library.list_library({**params, "offset": "2"}, actor=actor)["papers"]
            assert {row["id"] for row in first + second} == allowed
            assert len(first) == 2
    assert paper_library.list_library({"compact": "1", "rows_only": "1", "favorite": "1"}, actor="") == {"papers": []}


def test_small_page_reads_only_bounded_index_rows(monkeypatch):
    store = IndexStore()
    seed(store)
    observed = []
    monkeypatch.setattr('management_portal.society_service.shared.resource_index_store.readable_flags',
                        lambda rows, actor: observed.append(len(rows)) or [True] * len(rows))
    result = store.query(resource_types=["paper"], paper_rows={}, actor="alice", limit=3)
    assert len(result["resources"]) == 3
    assert observed == [3]


def test_batch_ids_preserve_order_and_cross_500_without_full_library(monkeypatch):
    store = IndexStore()
    records = seed(store, 600)
    monkeypatch.setattr(paper_search, "get_resource_service", lambda: store)
    observed = []
    def readable(rows, actor):
        observed.append(len(rows))
        return [r["resource_id"] != records[3]["resource_id"] for r in rows]
    monkeypatch.setattr('management_portal.society_service.shared.resource_index_store.readable_flags', readable)
    identifiers = [r["resource_id"] for r in reversed(records[:501])]
    requested = identifiers + [identifiers[0], "paper_ffffffffffff"]
    with mock.patch.object(paper_search, "resource_index_papers", side_effect=AssertionError("all rows")), \
         mock.patch('management_portal.features.paper.store.PaperStore.manifest_paths', side_effect=AssertionError("scan")):
        rows = paper_search.resource_index_papers_by_ids(requested, actor="alice")
        assert [r["id"] for r in rows] == [i for i in identifiers if i != records[3]["resource_id"]]
        assert paper_search.resource_index_papers_by_ids([], actor="alice") == []
    assert max(observed) <= 500
    assert sum(observed) == 501


def test_paging_observes_committed_incremental_changes_without_reloading_cache(monkeypatch):
    writer = IndexStore()
    records = seed(writer)
    reader = IndexStore()
    monkeypatch.setattr('management_portal.society_service.shared.resource_index_store.readable_flags',
                        lambda rows, actor: [True] * len(rows))
    target = records[0]["resource_id"]
    writer.apply(ChangeSet(adapter="paper", upserts=({**records[0], "title": "Changed"},)))
    options = {"ids": [target]}
    assert reader.query(resource_types=["paper"], paper_rows=options)["resources"][0]["title"] == "Changed"
    writer.apply(ChangeSet(adapter="paper", deletes=(target,)))
    assert reader.query(resource_types=["paper"], paper_rows=options)["resources"] == []


@pytest.mark.parametrize("shared_pool", [False, True])
def test_paper_rows_through_resource_rpc(resource_connection, monkeypatch, shared_pool):
    """Use the production service boundary with dedicated and schema-sharing pools."""
    from management_portal.workbench.integration.resource_index_backend import ResourceIndexService

    configure_runtime(society_read_worker=str('1' if shared_pool else '0').lower() not in {'0', 'false', 'no', 'off', ''})
    store = IndexStore()
    records = seed(store, 4)
    service, client = resource_connection
    service._index_provider = ResourceIndexService(store=store, adapters=[], start_worker=False)
    monkeypatch.setattr('management_portal.society_service.shared.resource_index_store.readable_flags',
                        lambda rows, actor: [True] * len(rows))
    monkeypatch.setattr(paper_search, "get_resource_service", lambda: client)
    monkeypatch.setattr(paper_recent, "get_resource_service", lambda: client)
    identifiers = [r["resource_id"] for r in records]
    result = paper_search.resource_index_papers_by_ids(identifiers, actor="alice")
    assert [row["id"] for row in result] == identifiers

    for identifier in identifiers:
        paper_recent.record_open({"paper_id": identifier, "expected_principal": "alice"}, actor="alice")
    presentation_store.set_favorite("alice", "paper", identifiers[1], True)
    monkeypatch.setattr(http_auth, "_get_agent_api_auth", lambda request: {"username": "alice"})
    monkeypatch.setattr(http_paper, "authorize_api", lambda request, auth, **kwargs: auth["username"])
    server, thread, origin = _server()
    try:
        def get(path):
            with urllib.request.urlopen(origin + "/paper/api/" + path) as response:
                assert response.status == 200
                return json.load(response)

        first = get("recent-reading?limit=2&cursor=")
        assert [row["id"] for row in first["papers"]] == identifiers[:1:-1]
        second = get("recent-reading?limit=2&cursor=" + first["next_cursor"])
        assert [row["id"] for row in second["papers"]] == identifiers[1::-1]
        assert second["papers"][0]["favorite"] is True
        assert second["next_cursor"] == ""
        favorites = get("library?compact=1&rows_only=1&favorite=1&limit=50&offset=0")
        assert [row["id"] for row in favorites["papers"]] == [identifiers[1]]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_catalog_sync_uses_only_changed_ids_for_reviews_and_bookmarks(monkeypatch):
    from management_portal.features.paper import state_store as paper_state_store
    from management_portal.resources import access

    monkeypatch.setattr("management_portal.permission_system.paper_catalog_access",
                        lambda actor, prev: {"cursor": "stable", "reset": False, "ids": [], "more": False},
                        raising=False)
    store = IndexStore()
    first, other = seed(store, count=2)
    ids = [row["resource_id"] for row in (first, other)]
    monkeypatch.setattr(access.ResourceAccessPolicy, "readable_ids", lambda self, candidates, *, actor: set(candidates))
    monkeypatch.setattr(paper_search, "get_resource_service", lambda: store)
    monkeypatch.setattr("management_portal.resources.get_resource_service", lambda: store)
    request = {"principal": "alice", "cursor": None}
    with mock.patch.object(paper_library, "list_library", side_effect=AssertionError("full projection")):
        response = paper_library.sync_catalog(request, "alice")
        assert response["reset"] and {row["id"] for row in response["upserts"]} == set(ids)
        request["cursor"] = response["cursor"]
        paper_state_store.append("reviews", {"review_id": "test-review", "paper_id": ids[0]})
        presentation_store.set_favorite("alice", "paper", ids[1], True)
        current = paper_library.sync_catalog(request, "alice")
        assert current["favorite_ids"] == [ids[1]]
        assert [(row["id"], row["review_count"]) for row in current["upserts"]] == [(ids[0], 1)]
        assert not current["more"] and not current["reset"]
        request["cursor"] = current["cursor"]
        assert paper_library.sync_catalog(request, "alice")["upserts"] == []
        paper_state_store.delete("reviews", "test-review")
        presentation_store.forget_favorite_target("paper", ids[1])
        current = paper_library.sync_catalog(request, "alice")
        assert current["favorite_ids"] == []
        assert [(row["id"], row["review_count"]) for row in current["upserts"]] == [(ids[0], 0)]
        with pytest.raises(PermissionError):
            paper_library.sync_catalog(request, "bob")

def test_catalog_index_only_authorizes_changed_ids_and_emits_known_removals(monkeypatch):
    from management_portal.resources.access import ResourceAccessPolicy

    store = IndexStore()
    records = seed(store, 3)
    ids = [record["resource_id"] for record in records]
    hidden = ids[2]
    inspected = []
    def readable(self, candidates, *, actor):
        inspected.extend(candidates)
        return set(candidates) - {hidden}
    monkeypatch.setattr(ResourceAccessPolicy, "readable_ids", readable)
    monkeypatch.setattr("management_portal.permission_system.paper_catalog_access",
                        lambda actor, prev: {"cursor": "stable", "reset": False, "ids": [], "more": False},
                        raising=False)
    cursor = None
    def poll():
        nonlocal cursor
        page = store.query(actor="alice", resource_types=["paper"],
                           paper_rows={"catalog_changes": True, "cursor": cursor})
        cursor = page["cursor"]
        return page
    first = poll()
    assert first["reset"] and {r["resource_id"] for r in first["upserts"]} == set(ids[:2])
    assert first["removed"] == []
    inspected.clear()
    assert not poll()["upserts"] and inspected == []
    new = {**records[0], "resource_id": "paper_abcdef012345"}
    store.apply(ChangeSet(adapter="paper", upserts=(new,)))
    assert [r["resource_id"] for r in poll()["upserts"]] == [new["resource_id"]]
    assert inspected == [new["resource_id"]]
    inspected.clear()
    store.apply(ChangeSet(adapter="paper", upserts=({**records[0], "title": "Updated"},)))
    assert [r["title"] for r in poll()["upserts"]] == ["Updated"]
    assert inspected == ids[:1]
    inspected.clear()
    store.apply(ChangeSet(adapter="paper", deletes=(ids[1], hidden)))
    assert set(poll()["removed"]) == {hashlib.sha256(key.encode()).hexdigest() for key in (ids[1],hidden)}
    assert set(inspected) == {ids[1], hidden}


def test_catalog_bootstrap_replays_inflight_edits_after_restart(monkeypatch):
    from management_portal.resources import resource_index_paper_changes as feed

    monkeypatch.setattr(feed, "PAGE_SIZE", 2)
    monkeypatch.setattr("management_portal.permission_system.paper_catalog_access",
                        lambda actor, prev: {"cursor": "stable", "reset": False, "ids": [], "more": False})
    monkeypatch.setattr("management_portal.resources.access.ResourceAccessPolicy.readable_ids",
                        lambda self, candidates, *, actor: set(candidates))
    store = IndexStore()
    records = seed(store, 4)
    def page(index, cursor):
        return index.query(actor="alice", resource_types=["paper"],
                           paper_rows={"catalog_changes": True, "cursor": cursor})
    first = page(store, None)
    assert first["reset"] and first["more"] and len(first["upserts"]) == 2
    delivered = {r["resource_id"] for r in first["upserts"]}
    deleted, edited = [r for r in records if r["resource_id"] in delivered]
    assert first["cursor"]["after"] not in {r["resource_id"] for r in records}
    store.apply(ChangeSet(adapter="paper", deletes=(deleted["resource_id"],),
                          upserts=({**edited, "title": "Changed mid-scan"},)))
    reader = IndexStore()
    second = page(reader, first["cursor"])
    assert not second["reset"] and second["more"] and len(second["upserts"]) == 2
    delta = page(reader, second["cursor"])
    assert not delta["more"] and not delta["reset"]
    assert delta["removed"] == [hashlib.sha256(deleted["resource_id"].encode()).hexdigest()]
    assert [row["title"] for row in delta["upserts"]] == ["Changed mid-scan"]


def test_keyword_candidates_rank_authorized_body_hits_without_opening_library(monkeypatch, tmp_path):
    from management_portal.features.paper import resource_index as paper_resource_index, store as paper_store

    store = IndexStore()
    papers = seed(store, 5)
    adapter = paper_resource_index.PaperManifestAdapter()
    body = tmp_path / "analysis.md"
    body.write_text("A result about Straße deployment.", encoding="utf-8")
    originals = []
    for row, title, searchable in zip(papers, (
        "Yearbook", "STRASSE", "Quarterly", "Hidden", "Unrelated",
    ), (True, False, False, True, False)):
        original = {**row["attributes"], "id": row["resource_id"], "title": title,
                    "abstract": "Straße comparison" if title == "Quarterly" else "Unrelated abstract"}
        if searchable:
            original["analysis_path"] = str(body)
        originals.append(original)
    real_path = paper_search._safe_file_path
    def resolve(path):
        assert not paper_store.LOCK._is_owned()
        return body if path == str(body) else real_path(path)
    monkeypatch.setattr(paper_search, "_safe_file_path", resolve)
    projected = tuple(adapter._record_for_paper(paper) for paper in originals)
    assert "strasse deployment" in projected[0]["_paper_keyword_text"]
    store.apply(ChangeSet(adapter="paper", upserts=projected))

    from management_portal.resources.query import ResourceQuery, query_records
    listing = query_records(projected, ResourceQuery.from_kwargs({"include_attributes": True}),
                            access_policy=mock.Mock(readable_ids=lambda ids, actor: set(ids)))
    assert len(listing["resources"]) == len(projected)
    assert all("_paper_keyword_text" not in row for row in listing["resources"])

    monkeypatch.setattr(paper_search, "get_resource_service", lambda: store)
    monkeypatch.setattr('management_portal.society_service.shared.resource_index_store.readable_flags',
                        lambda items, actor: [r["resource_id"] != papers[3]["resource_id"] for r in items])
    with (
        mock.patch.object(paper_library, "resource_index_papers", side_effect=AssertionError("full library")),
        mock.patch.object(paper_search, "_paper_search_text", side_effect=AssertionError("Paper file access")),
    ):
        result = paper_library.list_library({"q": "STRAẞE", "compact": "1", "rows_only": "1"}, actor="alice")
        assert [p["id"] for p in result["papers"]] == [
            papers[1]["resource_id"], papers[2]["resource_id"], papers[0]["resource_id"],
        ]
        matches = paper_library.list_library({"q": "strasse", "compact": "1", "matches_only": "1"}, actor="alice")
        assert matches["summary"] == {"visible_count": 3}
        assert [row["id"] for row in matches["papers"]] == [row["id"] for row in result["papers"]]
    assert all("_paper_keyword_text" not in r and "_paper_keyword_source" not in r for r in result["papers"])
