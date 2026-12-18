from __future__ import annotations

import heapq
import json
import time
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .access import ResourceAccessPolicy
from . import timing
from .contracts import INDEX_ONLY_FIELDS, ResourceQuery, empty_query_result
from management_common.text_values import stripped_text


def _copy(value: object) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False))


def readable_flags(
    records: Sequence[Mapping[str, Any]],
    actor: str,
    *,
    access_policy: ResourceAccessPolicy | None = None,
) -> list[bool]:
    """Whether the actor may read each record, decided in one permission batch."""
    policy = access_policy or ResourceAccessPolicy()
    identifiers = [str(record.get("resource_id") or record.get("root_id") or "") for record in records]
    readable = policy.readable_ids([identifier for identifier in identifiers if identifier], actor=actor)
    return [bool(identifier) and identifier in readable for identifier in identifiers]


def _score(record: Mapping[str, Any], query: str) -> float:
    needle = query.casefold().strip()
    if not needle:
        return 1.0
    best = 0.0
    values = record.get("search_terms")
    if not isinstance(values, (list, tuple, set)):
        values = (
            record.get("resource_id"),
            record.get("title"),
            record.get("summary"),
        )
    summary = stripped_text(record.get("summary")).casefold()
    identity_terms = {
        stripped_text(record.get("resource_id")).casefold(),
        stripped_text(record.get("title")).casefold(),
    }
    for value in values:
        term = stripped_text(value).casefold()
        if not term:
            continue
        if term == summary and term not in identity_terms:
            continue
        if term == needle:
            return 1000.0
        elif term.startswith(needle):
            best = max(best, 700.0 - min(len(term), 300) * 0.01)
        else:
            position = term.find(needle)
            if position >= 0:
                best = max(
                    best,
                    400.0 - position - min(len(term), 300) * 0.01,
                )
    return best


def score_id_title(record: Mapping[str, Any], query: str) -> float:
    return _score(
        {"search_terms": (record.get("resource_id"), record.get("title"))},
        query,
    )


def _exact_resource_id(
    records: Iterable[Mapping[str, Any]],
    query: ResourceQuery,
) -> str:
    if not query.q:
        return ""
    return (
        query.q
        if any(stripped_text(record.get("resource_id")) == query.q for record in records)
        else ""
    )


def _matches_filters(
    attributes: Mapping[str, Any],
    query: ResourceQuery,
) -> bool:
    for key, expected in query.filters.items():
        raw_value = attributes.get(key)
        values = (
            raw_value
            if isinstance(raw_value, (list, tuple, set, frozenset))
            else (raw_value,)
        )
        if expected and not any((text := stripped_text(value)) and text in expected for value in values):
            return False
    return True


def _matches_query(
    record: Mapping[str, Any],
    query: ResourceQuery,
    *,
    exact_resource_id: str,
) -> bool:
    if (
        exact_resource_id
        and stripped_text(record.get("resource_id")) != exact_resource_id
    ):
        return False
    if query.resource_types and stripped_text(record.get("resource_type")) not in query.resource_types:
        return False
    if query.facets and not query.facets.issubset(stripped_text(value) for value in record.get("facets") or ()):
        return False
    if not (query.projects or query.statuses or query.attribute_filters):
        return True
    attributes = record.get("attributes")
    if not isinstance(attributes, Mapping):
        attributes = {}
    if query.projects and query.projects.isdisjoint(stripped_text(value) for value in attributes.get("project_ids") or ()):
        return False
    if query.statuses and stripped_text(attributes.get("status")) not in query.statuses:
        return False
    return not query.attribute_filters or _matches_filters(attributes, query)


def prefilter_query_candidates(
    records: Iterable[Mapping[str, Any]],
    query: ResourceQuery,
) -> list[Mapping[str, Any]]:
    """Apply filters backed by stable index fields before dynamic projection."""
    stable = ResourceQuery(q=query.q, resource_types=query.resource_types, facets=query.facets)
    return filter_query_candidates(records, stable)


def filter_query_candidates(
    records: Iterable[Mapping[str, Any]],
    query: ResourceQuery,
    *,
    scores: dict[int, float] | None = None,
) -> list[Mapping[str, Any]]:
    """Apply all actor-independent filters after dynamic record projection."""
    # A reusable sequence can find an exact ID before scoring unrelated text.
    streaming = bool(query.q) and not isinstance(records, Sequence)
    exact_resource_id = "" if streaming else _exact_resource_id(records, query)
    selected = []
    for record in records:
        # An exact ID rules out even earlier text matches, including when
        # the exact record itself fails a filter. Don't buffer the whole input.
        if streaming and stripped_text(record.get("resource_id")) == query.q:
            streaming = False
            exact_resource_id = query.q
            if scores is not None:
                for match in selected:
                    scores.pop(id(match), None)
            selected.clear()
        if not _matches_query(record, query, exact_resource_id=exact_resource_id):
            continue
        score = 1000.0 if exact_resource_id else 1.0
        if query.q and not exact_resource_id:
            score = _score(record, query.q)
        if score <= 0:
            continue
        selected.append(record)
        if scores is not None:
            scores[id(record)] = score
    return selected


def query_records(
    records: Iterable[Mapping[str, Any]],
    query: ResourceQuery,
    *,
    index_updated_at: str = "",
    exact_address: bool = False,
    access_policy: ResourceAccessPolicy | None = None,
    _filtered_scores: Mapping[int, float] | None = None,
) -> dict[str, Any]:
    """Rank with fresh permissions. Optional scores belong only to the same
    query's post-projection filter pass and unchanged record objects; callers
    must not mutate records between that pass and ranking. Never cache access.
    """
    mark = time.perf_counter()
    candidates = records if isinstance(records, Sequence) else list(records)
    exact_resource_id = _exact_resource_id(candidates, query) if _filtered_scores is None else ""
    access_policy = access_policy or ResourceAccessPolicy()
    readable = access_policy.readable_ids(
        [str(record.get("resource_id") or "") for record in candidates], actor=query.actor,
    )
    total = 0
    can_fill_page = query.offset < len(candidates)

    def ranked():
        nonlocal total
        for record in candidates:
            if record.get("resource_id") not in readable:
                continue
            if _filtered_scores is not None:
                score = _filtered_scores.get(id(record), 0.0)
            elif _matches_query(record, query, exact_resource_id=exact_resource_id):
                score = 1000.0 if exact_address or exact_resource_id else _score(record, query.q)
            else:
                continue
            if score > 0:
                total += 1
                if can_fill_page:
                    yield score, record

    rank_key = lambda row: (
        -row[0],
        stripped_text(row[1].get("resource_type")),
        stripped_text(row[1].get("title")).casefold(),
        stripped_text(row[1].get("resource_id")),
    )
    result = empty_query_result(query, index_updated_at=index_updated_at)
    end = query.offset + query.limit
    # Count every authorized hit while retaining only the requested prefix.
    if end < len(candidates):
        selected = heapq.nsmallest(end, ranked(), key=rank_key)[query.offset:]
    else:
        selected = sorted(ranked(), key=rank_key)[query.offset:end]
    result["total"] = total
    mark = timing.lap("select_and_rank", mark)
    resources = []
    # Leave out what the result never carries before copying: the search
    # terms (and unrequested attributes) were copied and then dropped.
    omitted = {"search_terms", *INDEX_ONLY_FIELDS}
    if not query.include_attributes:
        omitted.add("attributes")
    for score, record in selected:
        item = _copy({key: value for key, value in record.items() if key not in omitted})
        if query.q:
            item["score"] = round(score, 3)
        resources.append(item)
    timing.lap("copy_results", mark)
    result["resources"] = resources
    return result
