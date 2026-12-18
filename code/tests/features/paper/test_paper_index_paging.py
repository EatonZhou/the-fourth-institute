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


def test_chat_collection_keeps_selection_order_actor_and_empty_scope(monkeypatch):
    """集合讨论按当前用户批读选中的论文，空集和权限收回都不会扩大范围。"""
    from management_portal.features.paper import chat_context

    store = IndexStore()
    records = seed(store, 504)
    ids = [record["resource_id"] for record in records]
    seen = []

    def authorize(rows, actor):
        seen.append((actor, len(rows)))
        return [actor == "alice" and r["resource_id"] != ids[1] for r in rows]

    monkeypatch.setattr("management_portal.society_service.shared.resource_index_store.readable_flags", authorize)
    service = mock.Mock(wraps=store)
    monkeypatch.setattr(paper_search, "get_resource_service", lambda: service)

    def prepare(actor, context):
        return chat_context.workspace_context("paper-collection:example", "Title", context,
                                              actor=actor, include_prompt_context=True)["prompt_context"]

    selected = [ids[2], ids[1], ids[0], ids[2], *ids[3:501]]
    prompt = prepare("alice", {"paper_ids": selected})
    assert "visible papers in collection: 500" in prompt
    assert prompt.index(ids[2]) < prompt.index(ids[0]) and prompt.count(ids[2]) == 1
    assert ids[1] not in prompt and ids[501] not in prompt
    assert seen == [("alice", 500), ("alice", 1)]
    assert [len(call.kwargs["paper_rows"]["ids"]) for call in service.query.call_args_list] == [500, 1]
    assert "visible papers in collection: 0" in prepare("bob", {"paper_ids": ids[:2]})
    assert seen[-1] == ("bob", 2)
    current = prepare("alice", {"paper_ids": [ids[1]], "collection_items": [
        {"title": "DBLP entry", "registered_paper_id": ids[1]}]})
    assert "DBLP entry" in current and ids[1] not in current and ids[0] not in current
    service.query.reset_mock()
    for empty in ({"paper_ids": []}, {"collection_items": []}):
        assert "visible papers in collection: 0" in prepare("alice", empty)
    service.query.assert_not_called()
    prepare("alice", {})
    assert service.query.call_args.kwargs["actor"] == "alice"
    assert service.query.call_args.kwargs["paper_rows"] == {"keyword": "title"}
    assert service.query.call_args.kwargs["limit"] == 30


def test_unknown_collection_does_not_expand_to_the_whole_library(monkeypatch):
    """不存在的收集任务按任务缺失处理，不能静默退回所有论文。"""
    from management_portal.features.paper import collection_jobs

    monkeypatch.setattr(collection_jobs, "_paper_collection_job_by_id", lambda _: None)
    forbidden = mock.Mock(side_effect=AssertionError("read the whole Library"))
    monkeypatch.setattr(paper_library, "resource_index_papers", forbidden)
    monkeypatch.setattr(paper_library, "resource_index_paper_rows", forbidden)
    monkeypatch.setattr(paper_library.paper_favorites, "favorite_ids", lambda *_: [])
    for params in ({}, {"compact": "1", "rows_only": "1"}):
        with pytest.raises(KeyError, match="paper collection job not found"):
            paper_library.list_library({"collector": "missing", **params}, actor="alice")
    forbidden.assert_not_called()


def test_ranked_library_uses_one_job_snapshot_and_only_selected_rows(monkeypatch):
    """收集结果与摘要来自同一版本，筛选保留原排名并只读取可见交集。"""
    from management_portal.features.paper import collection_jobs

    store = IndexStore()
    ids = [r["resource_id"] for r in seed(store)]
    service = mock.Mock(wraps=store)
    monkeypatch.setattr(paper_search, "get_resource_service", lambda: service)
    monkeypatch.setattr("management_portal.society_service.shared.resource_index_store.readable_flags",
                        lambda rows, actor: [actor == "alice" and r["resource_id"] != ids[4] for r in rows])
    monkeypatch.setattr(paper_library.paper_favorites, "favorite_ids", lambda *a, **kw: [ids[2], ids[3], ids[4]])
    job = {"job_id": "collector-a", "status": "done", "registered_count": 0,
           "results": [{"paper_id": ids[index]} for index in (4, 3, 3, 1, 2)]}
    read = mock.Mock(return_value=job)
    monkeypatch.setattr(collection_jobs, "_paper_collection_job_by_id", read)
    params = {"collector": job["job_id"], "compact": "1", "favorite": "1"}
    page = paper_library.list_library({**params, "rows_only": "1"}, actor="alice")
    read.assert_called_once_with(job["job_id"])
    assert service.query.call_count == 1
    assert set(service.query.call_args.kwargs["paper_rows"]["ids"]) == set(ids[2:5])
    assert [(p["id"], p["collection_rank"]) for p in page["papers"]] == [(ids[3], 2), (ids[2], 5)]
    read.reset_mock()
    rows = paper_search.resource_index_papers_by_ids(ids, actor="alice")
    monkeypatch.setattr(paper_library, "resource_index_papers", lambda **kw: rows)
    full = paper_library.list_library(params, actor="alice")
    read.assert_called_once_with(job["job_id"])
    assert full["papers"] == page["papers"]
    assert full["summary"]["paper_collection"]["result_count"] == 4
    assert full["summary"]["paper_collection"]["registered_count"] == 0
    assert full["summary"]["paper_count"] == 59
    monkeypatch.setattr(paper_library.semantic_search_jobs, "search_view", lambda *a, **kw: {
        "summary": {"status": "done"}, "result_map": {
            ids[2]: {"rank": 8, "score": 70, "reason": "Match"}, ids[4]: {"rank": 1, "score": 90, "reason": "Other"},
        }})
    result = paper_library.list_library({**params, "rows_only": "1", "semantic": "search"}, actor="alice")
    assert [(p["id"], p["semantic_rank"], p["semantic_reason"]) for p in result["papers"]] == [(ids[2], 8, "Match")]
    read.assert_called_once_with(job["job_id"])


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


def test_ccf_registration_query_cost_and_visibility_through_resource_rpc(resource_connection, monkeypatch):
    """Compare full discovery and CCF over the same RPC, including an ACL change on a cache hit."""
    from management_portal.features.paper import ccf
    from management_portal.resources import access
    from management_portal.society_service import business_fact_views
    from management_portal.workbench.integration.resource_index_backend import ResourceIndexService

    service, client = resource_connection
    store = IndexStore()
    service._index_provider = ResourceIndexService(store=store, adapters=[], start_worker=False)
    records = [
        resource_record(resource_id=f"paper_{i:012x}", resource_type="paper", title=f"Unrelated {i}",
                        adapter="paper", summary="Abstract " + "x" * 1024, attributes={"tags": ["unused"]})
        for i in range(601)
    ]
    ids = [row["resource_id"] for row in records]
    records[0]["title"] = "A title"
    records[1]["title"] = "B title"
    for row in records[:2]:
        row["attributes"]["identifiers"] = {"doi": "https://doi.org/10.test/d"}
    records[2]["title"] = "Exact match"
    records[3]["title"] = "Long " + "题" * 40 + " plus"
    records[4]["title"] = "Deleted"
    store.apply(ChangeSet(adapter="paper", upserts=tuple(records)))
    monkeypatch.setattr(business_fact_views, "deleted_resource_keys", lambda keys: {("paper", ids[4])})
    calls = []
    visible = {"alice": set(ids) - {ids[0]}, "bob": {ids[0]}}
    def permitted(self, candidates, *, actor):
        calls.append((actor, set(candidates)))
        return visible[actor].intersection(candidates)
    monkeypatch.setattr(access.ResourceAccessPolicy, "readable_ids", permitted)
    responses = []
    def query(**kwargs):
        result = client.query(**kwargs)
        responses.append(result)
        return result
    monkeypatch.setattr(paper_search, "get_resource_service", lambda: mock.Mock(query=query))
    old = paper_search.resource_index_papers(actor="alice")
    assert len(old) == 599
    assert [row["id"] for row in old if row.get("identifiers")] == [ids[1]]
    baseline = len(json.dumps(responses.pop(), ensure_ascii=False).encode())
    calls.clear()
    cached = {"papers": [
        {"title": "Missing"}, {"title": "Exact match", "doi": "10.test/d"},
        {"title": "Deleted"}, {"title": "Long" + "题" * 40}, {"title": "Exact match"},
    ]}
    monkeypatch.setattr(ccf, "ccf_papers_cache", lambda params: cached)
    monkeypatch.setattr(ccf, "_read_ccf_enrichment", lambda item: {})
    def registered(actor):
        return [item["registered_paper_id"] for item in ccf.ccf_papers(actor=actor)["papers"]]

    assert registered("alice") == [ids[1], ids[3], ids[2], "", ""]
    assert calls == [("alice", set(ids[:4]))]
    assert responses == [{"registrations": ["", ids[1], "", ids[3], ids[2]]}]
    compact = len(json.dumps(responses[0], ensure_ascii=False).encode())
    print(f"CCF resource response {baseline} -> {compact} bytes, {len(old)} rows -> 0, checked {len(calls[0][1])} IDs")
    assert registered("bob") == [ids[0], "", "", "", ""]
    visible["alice"].remove(ids[1])
    assert registered("alice") == [ids[2], ids[3], ids[2], "", ""]
    assert all("registered" not in row and "registered_paper_id" not in row for row in cached["papers"])
    assert paper_search.resource_index_registrations([], actor="alice") == []
    assert len(responses) == 3



def test_ccf_matches_manifest_identity_across_title_changes_without_publishing_keys(tmp_path, monkeypatch):
    """保留登记时的 DOI 和 DBLP 身份，仅可见的对应论文 ID 离开匹配入口。"""
    from management_portal.features.paper import resource_index, store as paper_store
    from management_portal.resources.access import ResourceAccessPolicy
    from management_portal.resources.contracts import INDEX_ONLY_FIELDS

    rid = "paper_000000000fa1"
    manifest = {"paper_id": rid, "title": "A corrected title", "year": "2026",
                "identifiers": {"doi": "https://doi.org/10.test/ABC", "dblp": "conf/ex/a",
                                "dblp_url": "https://dblp.org/rec/conf/ex/a", "other": "private"}}
    paper = paper_store.PAPER_STORE.manifest_to_paper(manifest, tmp_path)
    record = resource_index.PaperManifestAdapter()._record_for_paper(paper_store._paper_public(paper))
    assert set(record["_paper_identifiers"]) == {"doi", "dblp", "dblp_url"}
    store = IndexStore()
    store.apply(ChangeSet(adapter="paper", upserts=(record,)))
    monkeypatch.setattr(ResourceAccessPolicy, "readable_ids", lambda self, ids, *, actor: set(ids))
    monkeypatch.setattr("management_portal.permission_system.paper_catalog_access",
                        lambda actor, prev: {"cursor": "stable", "reset": False, "ids": [], "more": False})
    def query(**params):
        return store.query(actor="alice", resource_types=["paper"], **params)
    keys = [{"title": "Title as submitted", "doi": "10.test/abc"}, {"dblp_key": "conf/ex/a"},
            {"dblp_url": manifest["identifiers"]["dblp_url"]}, {"doi": "private"}]
    assert query(paper_rows={"registration_keys": keys}) == {"registrations": [rid, rid, rid, ""]}
    for rows in (query(include_attributes=True)["resources"], query(paper_rows={"ids": [rid]})["resources"],
                 query(paper_rows={"catalog_changes": True})["upserts"]):
        public = next(row for row in rows if row["resource_id"] == rid)
        assert not set(INDEX_ONLY_FIELDS).intersection(public)
        assert "identifiers" not in public["attributes"]
