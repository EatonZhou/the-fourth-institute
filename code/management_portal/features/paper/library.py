"""The library page: the paper list with its folders, filters and workflow, and the API description."""

from __future__ import annotations

import unicodedata

from management_portal.features.paper import favorites as paper_favorites, state_store as paper_state_store; from management_portal.identity import presentation_store; from management_portal.resources import semantic_search_jobs
from management_portal.features.paper.collection_jobs import _paper_collection_filter_summary, _paper_collection_result_map
from management_portal.features.paper.records import _paper_project_filter_values
from management_portal.features.paper.reviews import REVIEW_LENSES
from management_portal.features.paper.search import _filter_papers, resource_index_keyword_candidates, resource_index_papers, resource_index_paper_rows, resource_index_papers_by_ids
from management_portal.features.paper.store import DATA_ROOT, PAPER_STORE_ROOT


WORKFLOW_STEPS = [
    {
        "id": "search",
        "title": "Paper deep search",
        "summary": "围绕 topic、venue 或已有 seed paper 收集候选论文，形成可复用的 paper manifest。",
    },
    {
        "id": "read",
        "title": "Paper deep read",
        "summary": "读取 PDF、figure/table 和 captions，产出结构化 analysis markdown。",
    },
    {
        "id": "library",
        "title": "Paper library",
        "summary": "把 PDF、analysis、metadata 和 tags 放进同一套检索入口。",
    },
    {
        "id": "assistant",
        "title": "Research chat",
        "summary": "用库内 metadata、analysis 和 PDF text 支持单篇或全库问答。",
    },
    {
        "id": "review",
        "title": "Multi-reviewer review",
        "summary": "按 novelty、method、evaluation 三个视角生成独立评审和 author action memo。",
    },
]


def _paper_library_list_item(paper: dict) -> dict:
    keys = (
        "id", "title", "authors", "venue", "year", "session",
        "tags", "workload", "platform", "architecture", "optimization",
        "created_at", "updated_at", "has_pdf", "has_analysis", "has_summary",
        "semantic_rank", "semantic_score", "semantic_reason", "collection_rank",
    )
    item = {key: paper.get(key) for key in keys if paper.get(key) not in (None, "", [])}
    item["projects"] = _paper_project_filter_values(paper)
    abstract = str(paper.get("abstract") or "").strip()
    if abstract:
        if len(abstract) > 300:
            # Reserve one character for the ellipsis. Only use a whitespace
            # boundary in the final 40 characters, otherwise retain characters
            # so an earlier English term does not over-shorten a CJK abstract.
            preview = abstract[:299]
            if not abstract[299].isspace() and not preview[-1].isspace():
                start = max(0, len(preview) - 40)
                boundary = max((i for i in range(start, len(preview)) if preview[i].isspace()), default=-1)
                if boundary >= 0:
                    preview = preview[:boundary]
            while preview and (preview[-1].isspace() or unicodedata.category(preview[-1]).startswith("P")):
                preview = preview[:-1]
            abstract = preview + "…"
        item["abstract"] = abstract
    return item


def _paper_library_tree_item(paper: dict) -> dict:
    """Fields needed to browse and export papers before their row is shown."""
    return {"projects": _paper_project_filter_values(paper)} | {
        key: paper.get(key)
        for key in ("id", "title", "venue", "year", "session", "has_pdf")
        if paper.get(key) not in (None, "")
    }


def _paper_library_page_number(value: object, default: int, maximum: int) -> int:
    try:
        return max(0, min(maximum, int(value)))
    except (TypeError, ValueError):
        return default


def _paper_query_sort_key(paper: dict, query: object) -> tuple[int, int, str, str]:
    needle = str(query or "").strip().casefold()
    paper_id = str(paper.get("id") or "").strip().casefold()
    title = str(paper.get("title") or "").strip().casefold()
    if needle and (paper_id == needle or title == needle):
        relevance = 0
    elif needle and (paper_id.startswith(needle) or title.startswith(needle)):
        relevance = 1
    elif needle and (needle in paper_id or needle in title):
        relevance = 2
    else:
        tags = []
        for key in ("tags", "workload", "platform", "architecture", "optimization"):
            tags.extend(str(value or "").strip().casefold() for value in paper.get(key) or [])
        if needle and any(value == needle for value in tags):
            relevance = 3
        elif needle and any(needle in value for value in tags):
            relevance = 4
        else:
            metadata = "\n".join(
                str(paper.get(key) or "")
                for key in ("authors", "venue", "year", "session", "folder", "abstract", "status")
            ).casefold()
            relevance = 5 if needle and needle in metadata else 6
    try:
        year = -int(str(paper.get("year") or "0").strip())
    except ValueError:
        year = 0
    return relevance, year, str(paper.get("venue") or "").casefold(), title


def _folder_tree(papers: list[dict], *, include_papers: bool = True) -> list[dict]:
    by_venue: dict[str, dict] = {}
    for paper in papers:
        venue = str(paper.get("venue") or "Unsorted")
        year = str(paper.get("year") or "Unknown")
        session = str(paper.get("session") or "General")
        venue_node = by_venue.setdefault(venue, {"name": venue, "count": 0, "children": {}})
        venue_node["count"] += 1
        year_node = venue_node["children"].setdefault(year, {"name": year, "count": 0, "children": {}})
        year_node["count"] += 1
        session_node = year_node["children"].setdefault(session, {"name": session, "count": 0, "papers": []})
        session_node["count"] += 1
        if include_papers:
            session_node["papers"].append({
                "id": paper["id"],
                "title": paper["title"],
                "has_analysis": paper.get("has_analysis", False),
                "has_pdf": paper.get("has_pdf", False),
            })
    venues = []
    for venue in sorted(by_venue.values(), key=lambda item: (-item["count"], item["name"])):
        years = []
        for year in sorted(venue["children"].values(), key=lambda item: str(item["name"]), reverse=True):
            sessions = sorted(year["children"].values(), key=lambda item: (-item["count"], item["name"]))
            year["children"] = sessions
            years.append(year)
        venue["children"] = years
        venues.append(venue)
    return venues


def _filters(papers: list[dict]) -> dict:
    values = {"years": set(), "venues": set(), "tags": set(), "projects": set(), "workload": set(), "platform": set(), "architecture": set(), "optimization": set()}
    for paper in papers:
        if paper.get("year"):
            values["years"].add(str(paper["year"]))
        if paper.get("venue"):
            values["venues"].add(str(paper["venue"]))
        values["projects"].update(str(x) for x in _paper_project_filter_values(paper) if str(x).strip())
        for key in ("tags", "workload", "platform", "architecture", "optimization"):
            values[key].update(str(x) for x in paper.get(key) or [] if str(x).strip())
    return {
        "years": sorted(values["years"], reverse=True),
        "venues": sorted(values["venues"]),
        "tags": sorted(values["tags"]),
        "projects": sorted(values["projects"]),
        "workload": sorted(values["workload"]),
        "platform": sorted(values["platform"]),
        "architecture": sorted(values["architecture"]),
        "optimization": sorted(values["optimization"]),
    }


def list_library(params: dict | None = None, *, actor: str = "") -> dict:
    params = params or {}
    compact = str(params.get("compact") or "").strip().lower() in {"1", "true", "yes", "on"}
    rows_only = compact and str(params.get("rows_only") or "").strip() == "1"
    semantic_id = str(params.get("semantic") or "").strip()
    collector_id = str(params.get("collector") or "").strip()
    # These filters have exact index equivalents. Text/Unicode/project filters
    # retain the established search owner until their whole contract is indexed.
    if rows_only and not any(str(params.get(key) or "").strip() for key in (
        "q", "venue", "tag", "project", "registered", "semantic", "collector",
    )):
        options = {"year": str(params.get("year") or "").strip(),
                   "analysis": str(params.get("analysis") or "").strip().lower()}
        if str(params.get("favorite") or "").strip().lower() in {"1", "true", "yes", "on"}:
            options["ids"] = paper_favorites.favorite_ids(actor, params.get("archive", ""), owner=params.get("owner"))
        rows = resource_index_paper_rows(
            actor=actor, options=options,
            offset=_paper_library_page_number(params.get("offset"), 0, 2**63 - 1),
            limit=max(1, _paper_library_page_number(params.get("limit"), 100, 500)),
        )
        return {"papers": [_paper_library_list_item(paper) for paper in rows]}
    semantic_view = semantic_search_jobs.search_view(semantic_id, actor=actor, surfaces=("paper",)) if semantic_id else None
    keyword = str(params.get("q") or "").strip()
    matches_only = bool(keyword and compact and params.get("matches_only") == "1" and not semantic_id and not collector_id)
    favorites_only = str(params.get("favorite") or "").strip().lower() in {"1", "true", "yes", "on"}
    favorites = paper_favorites.favorite_ids(actor) if not rows_only else []
    selected = None
    if favorites_only:
        archive = params.get("archive") or ""
        selected = set(paper_favorites.favorite_ids(actor, archive, owner=params.get("owner")) if archive or rows_only or params.get("owner") else favorites)
    # The full response still describes the whole authorized library; rich
    # counts/facets use metadata only. A keyword page needs no full catalog.
    papers = resource_index_papers(actor=actor) if not (keyword and (rows_only or matches_only)) else []
    candidates = resource_index_keyword_candidates(actor=actor, params=params, favorite_ids=selected) if keyword else papers
    # SQL has matched the complete keyword corpus, including analysis and summary text.
    visible = _filter_papers(candidates, {**params, "q": ""} if keyword else params)
    if selected is not None:
        visible = [paper for paper in visible if paper.get("id") in selected]
    semantic_summary = semantic_view["summary"] if semantic_view else None
    semantic_results = semantic_view["result_map"] if semantic_view else {}
    semantic_rank = {paper_id: int(item.get("rank") or 0) - 1 for paper_id, item in semantic_results.items()}
    collection_summary = None
    collection_results = {}
    collection_rank = {}
    if semantic_id and semantic_summary:
        visible = [
            {
                **paper,
                "semantic_rank": semantic_results[str(paper.get("id") or "")]["rank"],
                "semantic_score": semantic_results[str(paper.get("id") or "")]["score"],
                "semantic_reason": semantic_results[str(paper.get("id") or "")]["reason"],
            }
            for paper in visible
            if str(paper.get("id") or "") in semantic_results
        ]
    elif collector_id:
        collection_summary = _paper_collection_filter_summary(collector_id)
        collection_results = _paper_collection_result_map(collector_id) if collection_summary else {}
        collection_rank = {paper_id: int(item.get("rank") or 0) - 1 for paper_id, item in collection_results.items()}
        if collection_summary:
            visible = [
                {
                    **paper,
                    "collection_rank": collection_results[str(paper.get("id") or "")]["rank"],
                }
                for paper in visible
                if str(paper.get("id") or "") in collection_results
            ]
    analysis_count = sum(1 for paper in papers if paper.get("has_analysis"))
    review_count = 0 if rows_only or matches_only else paper_state_store.count_for_papers("reviews", paper_ids=[paper["id"] for paper in papers])
    if semantic_rank:
        sorted_visible = sorted(
            visible,
            key=lambda p: (semantic_rank.get(str(p.get("id") or ""), 10_000), str(p.get("title") or "")),
        )
    elif collection_rank:
        sorted_visible = sorted(
            visible,
            key=lambda p: (collection_rank.get(str(p.get("id") or ""), 10_000), str(p.get("title") or "")),
        )
    elif str(params.get("q") or "").strip():
        sorted_visible = sorted(
            visible,
            key=lambda paper: _paper_query_sort_key(paper, params.get("q")),
        )
    else:
        sorted_visible = sorted(visible, key=lambda p: (str(p.get("year") or ""), str(p.get("venue") or ""), str(p.get("title") or ""), str(p.get("id") or "")), reverse=True)
    if rows_only:
        offset = _paper_library_page_number(params.get("offset"), 0, len(sorted_visible))
        limit = max(1, _paper_library_page_number(params.get("limit"), 100, 500))
        return {
            "papers": [_paper_library_list_item(paper) for paper in sorted_visible[offset:offset + limit]],
        }
    preview_limit = _paper_library_page_number(params.get("preview_limit"), 0, 500) if compact else 0
    if compact and preview_limit:
        library_papers = [
            _paper_library_list_item(paper) if index < preview_limit else _paper_library_tree_item(paper)
            for index, paper in enumerate(sorted_visible)
        ]
    elif compact:
        library_papers = [_paper_library_list_item(paper) for paper in sorted_visible]
    else:
        library_papers = sorted_visible
    if matches_only:
        return {"papers": library_papers, "folders": _folder_tree(visible, include_papers=False),
                "favorite_ids": favorites, "summary": {"visible_count": len(visible)}}
    return {
        "summary": {
            "paper_count": len(papers),
            "visible_count": len(visible),
            "analysis_count": analysis_count,
            "review_count": review_count,
            "data_root": str(DATA_ROOT),
            "paper_store_root": str(PAPER_STORE_ROOT),
            "semantic_search": semantic_summary,
            "paper_collection": collection_summary,
        },
        "papers": library_papers,
        "favorite_ids": favorites,
        "folders": _folder_tree(visible, include_papers=not compact),
        "filters": _filters(papers),
        "workflow": WORKFLOW_STEPS,
        "review_lenses": REVIEW_LENSES,
    }


def sync_catalog(request: dict, actor: str) -> dict:
    """Advance the authenticated browser's three independent change cursors."""
    from management_portal.resources import get_resource_service

    if not actor or request.get("principal") != actor:
        raise PermissionError("Paper catalog session changed")
    if "cursor" not in request:
        raise ValueError("Paper 目录已升级，请刷新页面以继续同步。")
    cursor = request["cursor"]
    if cursor is not None:
        if not isinstance(cursor, dict) or cursor.get("principal") != actor:
            raise ValueError("Invalid Paper catalog cursor")
        for name in ("reviews",):
            if type(cursor.get(name)) is not int or not 0 <= cursor[name] <= 2**63 - 1:
                raise ValueError("Invalid Paper catalog cursor")
    cursor = cursor or {}
    index = get_resource_service().query(
        actor=actor, resource_types=["paper"], paper_rows={"catalog_changes": True, "cursor": cursor.get("index")},
    )
    reset = index["reset"]
    limit = 128
    review_cursor, changed_reviews, more_reviews, review_reset = paper_state_store.catalog_review_changes(
        None if reset else cursor.get("reviews"), limit)
    if review_reset and not reset:
        return sync_catalog({"principal": actor, "cursor": None}, actor)
    favorites = presentation_store.favorite_ids(actor, "paper")

    papers = {}
    for record in index["upserts"]:
        attributes = record.get("attributes") or {}
        identifier = record["resource_id"]
        papers[identifier] = {**attributes, "id": identifier, "title": record["title"],
                              "abstract": record.get("summary") or attributes.get("abstract") or ""}
    review_only = [identifier for identifier in changed_reviews if identifier not in papers]
    if review_only:
        for paper in resource_index_papers_by_ids(review_only, actor=actor):
            papers[paper["id"]] = paper

    counts = paper_state_store.catalog_review_counts(papers)
    from hashlib import sha256
    upserts = [{**_paper_library_list_item(paper), "catalog_key": sha256(identifier.encode()).hexdigest(),
                "review_count": counts.get(identifier, 0)} for identifier, paper in papers.items()]
    return {"cursor": {"principal": actor, "index": index["cursor"],
                       "reviews": review_cursor},
            "more": index["more"] or more_reviews, "reset": reset,
            "upserts": upserts, "removed": index["removed"], "favorite_ids": favorites}


def api_docs() -> dict:
    return {
        "endpoints": [
            {"method": "GET", "path": "/paper/api/recent-reading?limit=&cursor=", "purpose": "The authenticated principal's readable recent papers, newest first; favorites remain independent."},
            {"method": "POST", "path": "/paper/api/recent-reading/open", "purpose": "Acknowledge a successfully opened reader with {paper_id,expected_principal}; compares the frozen bootstrap principal to authenticated actor, returning 409 session_changed on mismatch. Previews must not call this."},
            {"method": "POST", "path": "/paper/api/bibtex/export", "purpose": "Read-only BibTeX export with {paper_ids:[...]} or {favorites:true}; authenticated principal only, warnings separate from bibtex."},
            {"method": "GET", "path": "/paper/api/highlights?id=&document=", "purpose": "Read the authenticated actor's highlights for one visible Paper and PDF fingerprint."},
            {"method": "POST", "path": "/paper/api/highlights", "purpose": "Save personal highlights with {paper_id, document, operation:add, highlight:{id,text,rects:[{page,x,y,width,height}]}} or delete with operation:delete and id. Coordinates are page-relative 0–1; each request checks Paper read access."},
            {"method": "GET", "path": "/paper/api/library", "purpose": "List visible papers, filters, folder tree, workflow metadata, and the current actor's favorite_ids. favorite=1 intersects favorites with other filters."},
            {"method": "GET", "path": "/paper/api/archives", "purpose": "List archives with optional paper_id membership. Authenticated Residents can pass owner (user ID) to the archive endpoints and favorite-filtered library to manage that user’s named archives. Omit owner for personal use."},
            {"method": "POST", "path": "/paper/api/archives", "purpose": "Create a named personal archive with {name}."},
            {"method": "GET", "path": "/paper/api/archive-tree", "purpose": "List folders and paper placements for your named archive (?archive=...). Unplaced archive members are at root."},
            {"method": "POST", "path": "/paper/api/archive-folder", "purpose": "Create a folder with {archive, name, parent_id}; empty parent_id selects the root."},
            {"method": "POST", "path": "/paper/api/archive-placement", "purpose": "Add or move a readable paper pointer with {archive, paper_id, folder_id}; empty folder_id moves to the root."},
            {"method": "POST", "path": "/paper/api/favorites", "purpose": "Set membership with {paper_id, favorite: boolean, archive?: string}. Omitting archive selects the original favorites collection. Adding requires read access; removal remains possible after access loss."},
            {"method": "GET", "path": "/paper/api/papers/detail?id=...", "purpose": "Load one paper, analysis markdown, PDF URL, and reviews."},
            {"method": "builtin:paper", "path": "RefreshPaperDeepReadProvenance", "purpose": "Refresh the latest completed Analysis provenance from original input/reply usage with {paper_id, job_id, expected_analysis_sha256}. Requires contributor, preserves body and generation time, and never invokes a model."},
            {"method": "GET", "path": "/paper/api/papers/provenance-candidates", "purpose": "Inventory existing nonempty analysis and summary artifacts independently of Deep Read jobs, including artifact and usage digests."},
            {"method": "POST", "path": "/paper/api/papers/provenance", "purpose": "Resolve historical API or Agent provenance for an existing artifact using {paper_id, kind, expected_sha256, expected_usage_sha256, apply}. Original message/execution facts only, generation timestamp guard, preserve existing known fields, skip complete records. Updates usage sidecar only; never regenerates content or reads current model settings."},
            {"method": "POST", "path": "/paper/api/papers/registration-draft", "purpose": "Upload a PDF and start extracting editable registration metadata."},
            {"method": "GET", "path": "/paper/api/papers/registration-draft?upload_id=...", "purpose": "Read PDF registration metadata extraction status."},
            {"method": "POST", "path": "/paper/api/papers/register", "purpose": "Register metadata plus a PDF registration upload, PDF/analysis paths, or URLs. Send an Idempotency-Key header (1–200 printable ASCII characters without spaces) and reuse it with unchanged arguments after failure. Use a new key for a new operation or changed arguments. Without a key, each creation attempt is a new operation. Existing literature matches still merge Project associations."},
            {"method": "POST", "path": "/paper/api/papers/delete-pdf", "purpose": "Delete the current local PDF file and derived PDF text cache without deleting the paper record."},
            {"method": "POST", "path": "/paper/api/papers/assets/retry", "purpose": "Retry interrupted/failed PDF assets with {paper_id, job_id} from detail.assets_job. Requires contributor access; uses the current caller, reuses an active/completed job, rejects a replaced job. Re-extracts raw text, references and figures, without clean text or AI work."},
            {"method": "POST", "path": "/paper/api/papers/summary/retry", "purpose": "Retry the latest failed short-summary job with {paper_id, job_id}. Requires contributor; retains the failed run, creates a retry under the current caller, and reuses that retry on repeated requests. Read the summary from paper detail after completion."},
            {"method": "POST", "path": "/paper/api/reviews/create", "purpose": "Create a three-lens review draft for a paper."},
            {"method": "POST", "path": "/paper/api/reviews/start", "purpose": "Start or reuse the current actor's background review without waiting for the model."},
            {"method": "GET", "path": "/paper/api/reviews/status?paper_id=...", "purpose": "Recover the current actor's latest review job after reload; render results from paper reviews."},
            {"method": "builtin:paper", "path": "StartPaperDeepRead", "purpose": "Start a background PDF deep-read job and write analysis markdown."},
            {"method": "builtin:paper", "path": "GetPaperDeepReadStatus", "purpose": "Poll deep-read job status for a paper."},
            {"method": "builtin:paper", "path": "ListPaperDeepReadProvenanceCandidates", "purpose": "Read a full visible-library inventory and latest completed Deep Read job IDs eligible for provenance refresh. Never resumes or starts generation."},
            {"method": "POST", "path": "/paper/api/figures/extract", "purpose": "Extract embedded PDF figures and save figure metadata."},
            {"method": "POST", "path": "/paper/api/figures/explain", "purpose": "Start a background caption/context based explanation job for one figure."},
            {"method": "POST", "path": "/paper/api/figures/generate", "purpose": "Start a background image generation job for one figure (paper:figure-generation)."},
            {"method": "POST", "path": "/paper/api/figures/generated/delete", "purpose": "Delete one generated figure record and its stored image file."},
        ],
        "data_root": str(DATA_ROOT),
        "workflow": WORKFLOW_STEPS,
    }
