"""Papers from the resource index and the library query filter."""

from __future__ import annotations

from datetime import datetime

from management_portal.features.paper.records import _coerce_timestamp, _paper_project_filter_values
from management_portal.features.paper.store import PAPER_STORE, _paper_public, _read_text_preview, _safe_file_path, _summary_text
from management_portal.resources import get_resource_service


def _paper_search_text(paper: dict) -> str:
    parts = []
    for key in ("id", "paper_id", "title", "authors", "venue", "year", "session", "folder", "abstract", "status"):
        parts.append(str(paper.get(key) or ""))
    for key in ("tags", "workload", "platform", "architecture", "optimization"):
        parts.extend(str(x) for x in paper.get(key) or [])
    if paper.get("_store_root") or paper.get("analysis_path"):
        analysis_path = _safe_file_path(str(paper.get("analysis_path") or ""))
        parts.append(_read_text_preview(analysis_path, limit=40_000))
        parts.append(_summary_text(paper, limit=4000))
    return "\n".join(parts).casefold()


def _filter_papers(papers: list[dict], params: dict) -> list[dict]:
    query = str(params.get("q") or "").strip().casefold()
    years = set(filter(None, str(params.get("year") or "").split(",")))
    venue = str(params.get("venue") or "").strip().casefold()
    tag = str(params.get("tag") or "").strip().casefold()
    project = str(params.get("project") or "").strip().casefold()
    analysis = str(params.get("analysis") or "").strip().lower()
    registered = str(params.get("registered") or "").strip().lower()
    today = datetime.now().date()
    result = []
    for paper in papers:
        public = paper if {"has_pdf", "has_analysis", "has_summary"}.issubset(paper.keys()) else _paper_public(paper)
        if years and str(paper.get("year") or "") not in years:
            continue
        if venue and str(paper.get("venue") or "").casefold() != venue:
            continue
        if analysis == "ready" and not public["has_analysis"]:
            continue
        if analysis == "missing" and public["has_analysis"]:
            continue
        if registered == "today":
            created_at = _coerce_timestamp(paper.get("created_at"), default=0)
            if not created_at or datetime.fromtimestamp(created_at).date() != today:
                continue
        if tag:
            all_tags = []
            for key in ("tags", "workload", "platform", "architecture", "optimization"):
                all_tags.extend(str(x).casefold() for x in paper.get(key) or [])
            if tag not in all_tags:
                continue
        if project:
            project_values = []
            for value in _paper_project_filter_values(paper):
                text = str(value or "").strip().casefold()
                if text:
                    project_values.append(text)
                    project_values.append(f"project:{text}")
            if project not in project_values:
                continue
        if query and not paper.get("_paper_keyword_indexed"):
            if query not in _paper_search_text(paper) and not _legacy_keyword_match(paper, query):
                continue
        if "_paper_keyword_indexed" in paper:
            public = {key: value for key, value in public.items()
                      if key not in {"_paper_keyword_indexed", "_paper_keyword_source"}}
        result.append(public)
    return result


def _legacy_keyword_match(paper: dict, query: str) -> bool:
    """Read only authorized, unprojected Paper sources until index refresh."""
    source = paper.get("_paper_keyword_source")
    if not source or not (paper.get("has_analysis") or paper.get("has_summary")):
        return False
    manifest_path = _safe_file_path(str(source))
    if (manifest_path is None or manifest_path.name != "manifest.json"
            or not manifest_path.is_relative_to(PAPER_STORE.items_root.resolve())):
        return False
    manifest = PAPER_STORE.read_manifest(manifest_path)
    if not manifest:
        return False
    stored = PAPER_STORE.manifest_to_paper(manifest, manifest_path)
    if stored.get("id") != paper.get("id"):
        return False
    return query in _paper_search_text({**stored, **paper})


def resource_index_papers(*, actor: str = "") -> list[dict]:
    from management_portal.resources import resource_views

    return resource_views.paper_records(
        actor=actor,
        service=get_resource_service(),
    )


def resource_index_paper_rows(*, actor: str, options: dict, offset: int = 0, limit: int = 100) -> list[dict]:
    """Read a bounded, authorized page without manifests or a full index query."""
    payload = get_resource_service().query(
        actor=actor, resource_types=["paper"], include_attributes=True,
        paper_rows=options, offset=offset, limit=limit,
    )
    rows = []
    for record in payload["resources"]:
        row = {**record.get("attributes", {}), "id": record["resource_id"], "title": record["title"],
               "abstract": record.get("summary") or record.get("attributes", {}).get("abstract") or ""}
        if options.get("keyword"):
            row["_paper_keyword_indexed"] = record["_paper_keyword_indexed"]
            if not row["_paper_keyword_indexed"]:
                row["_paper_keyword_source"] = record.get("source", {}).get("path")
        rows.append(row)
    return rows


def resource_index_keyword_candidates(*, actor: str, params: dict, favorite_ids=None) -> list[dict]:
    """Fetch only authorized keyword candidates from the persisted Paper index."""
    options = {"keyword": str(params["q"]).strip().casefold(),
               "year": str(params.get("year") or "").strip(),
               "analysis": str(params.get("analysis") or "").strip().lower()}
    if favorite_ids is not None:
        options["ids"] = list(favorite_ids)
    candidates = []
    while True:
        rows = resource_index_paper_rows(actor=actor, options=options, offset=len(candidates), limit=500)
        candidates.extend(rows)
        if len(rows) < 500:
            return candidates


def resource_index_papers_by_ids(paper_ids, *, actor: str = "") -> list[dict]:
    """Distinct readable papers in request order; missing IDs are omitted.

    Each SQL request is bounded to 500 explicit IDs, including at the page
    boundary. No full-library query is used to recover missing IDs.
    """
    identifiers = list(dict.fromkeys(str(value) for value in paper_ids))
    found = {}
    for start in range(0, len(identifiers), 500):
        batch = identifiers[start:start + 500]
        for row in resource_index_paper_rows(actor=actor, options={"ids": batch}, limit=len(batch)):
            found[row["id"]] = row
    return [found[identifier] for identifier in identifiers if identifier in found]


def semantic_search_catalog(*, actor: str, project: str = "") -> list[dict]:
    papers = resource_index_papers(actor=actor)
    if project:
        papers = _filter_papers(papers, {"project": project})
    # A Paper search names its candidates and results by paper_id; an index record's own ID is "id".
    return [
        {**paper, "paper_id": paper.get("paper_id") or paper.get("id"),
         "projects": paper.get("projects") or paper.get("project_ids")}
        for paper in papers
    ]
