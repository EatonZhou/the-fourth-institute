"""Saved Semantic Searches: their records, their page operations and their runs.

A Saved Search belongs to one surface (``semantic_search_surfaces.SURFACES``).
Each surface declares where its searches are kept, which field identifies a
result and how a refresh treats the previous ranking; everything else is the
same for every surface.  ``shared_search_adapter`` runs a search against the
surface's authorized candidate catalog, and pages reach searches through
``list_searches``, ``start_search``, ``refresh_search``, ``delete_search``,
``get_search`` and ``search_view``.
"""
from __future__ import annotations

from management_common import clock
from dataclasses import dataclass

from management_portal.resources import search_identity_backend, semantic_search_store
from management_portal.notifications import publish_projection_change
from management_portal.resources.semantic_search_runs import SearchRunSuperseded, run_generation
from management_portal.resources.semantic_search_runtime import CONTRACT
from management_portal.resources.semantic_search_store import SearchStore
from management_portal.tools.semantic_search_surfaces import RESOURCE_SCOPES, canonical_surface

ACTIVE = ("queued", "running")


@dataclass(frozen=True)
class SearchSurface:
    name: str
    store: SearchStore
    # The field that names a result (and a candidate) of this surface.
    result_key: str
    # Results a public search record carries.
    shown_results: int
    # A refresh keeps the previous results and ranks only the other
    # candidates; the new ranking is merged in (Paper, decision_e37f240e186d).
    keeps_results: bool = False
    # "required": every search belongs to one project the actor can open
    # (WALL); "optional": a search may name a project that narrows its
    # candidates (Paper); "": searches have no project.
    project: str = ""


SURFACES = {
    "paper": SearchSurface("paper", semantic_search_store.PAPER_SEARCHES, "paper_id", 80,
                           keeps_results=True, project="optional"),
    "knowledge": SearchSurface("knowledge", semantic_search_store.KNOWLEDGE_SEARCHES, "kb_id", 120),
    **{scope: SearchSurface(scope, semantic_search_store.KNOWLEDGE_SEARCHES, "resource_id", 120)
       for scope in RESOURCE_SCOPES if scope != "knowledge"},
    "wall": SearchSurface("wall", semantic_search_store.BOARD_SEARCHES, "item_id", 200, project="required"),
}


def surface(value: object) -> SearchSurface:
    return SURFACES[canonical_surface(value)]


def resource_scope(value: object) -> str:
    """A resource catalog scope; an empty scope is Knowledge."""
    scope = str(value or "knowledge").strip().lower()
    if scope == "paper":
        from management_common.feature_contributions import contribution

        if contribution("semantic_search.paper_catalog") is not None:
            return scope
    if scope not in RESOURCE_SCOPES:
        raise ValueError(f"unsupported semantic search resource scope: {scope}")
    return scope


def _project(declared: SearchSurface, value: object, actor: str) -> str:
    key = str(value or "").strip()
    if declared.project == "required":
        from management_common.feature_contributions import contribution

        if not key:
            raise ValueError("WALL project required")
        verify = contribution("semantic_search.wall_project")
        if verify is None:
            raise RuntimeError("Wall semantic search is unavailable")
        verify(key, actor)
        return key
    return key if declared.project == "optional" else ""


def search_by_id(surface_name: str, search_id: str) -> dict | None:
    target = str(search_id or "").strip()
    if not target:
        return None
    declared = surface(surface_name)
    job = declared.store.get(target)
    return job if job and job['surface'] == declared.name else None


def set_search(surface_name: str, search_id: str, patch: dict, *,
               expected_generation: int | None = None, expected_status: tuple[str, ...] | None = None,
               expected_creator: str | None = None) -> dict:
    """Change one search; with ``expected_generation`` only while that run is still current."""
    declared = surface(surface_name)
    target = str(search_id or "").strip()
    if not target:
        raise ValueError("semantic search id required")
    with declared.store.locked():
        job = search_by_id(declared.name, target)
        if job is not None:
            if expected_generation is not None and (
                    run_generation(job) != expected_generation
                    or (expected_creator is not None and (
                        job.get("created_by") != expected_creator or job.get("execution_contract") != CONTRACT))
                    or (expected_status is not None and job.get("status") not in expected_status)):
                raise SearchRunSuperseded("semantic search run is no longer current")
            if "run_generation" in patch and patch["run_generation"] != run_generation(job):
                job = {key:value for key,value in job.items() if key not in (
                    'observation_pending','batch_count','completed_batch_count','input_failure','message_id')}
            found = {**job, **patch, "updated_at": int(clock.utc_now().timestamp())}
        else:
            if expected_generation is not None:
                raise SearchRunSuperseded("semantic search run is no longer current")
            found = {"search_id": target, "surface": declared.name, **patch, "updated_at": int(clock.utc_now().timestamp())}
        if found['search_id'] != target or found['surface'] != declared.name:
            raise ValueError('Search identity cannot be changed by a status update')
        declared.store.save(found, require_active=bool(job and expected_generation is not None and job["status"] in ACTIVE))
    publish_projection_change(
        "semantic-search", target,
        fields=[f"scope:{found.get('surface') or declared.name}"],
    )
    return found


def public_search(job: dict) -> dict:
    declared = surface(job.get("surface"))
    results = job.get("results") if isinstance(job.get("results"), list) else []
    return {
        "search_id": str(job.get("search_id") or ""),
        "search_kind": str(job.get("search_kind") or "semantic"),
        "surface": declared.name,
        "resource_scope": declared.name,
        "project": str(job.get("project") or ""),
        "query": str(job.get("query") or ""),
        "status": str(job.get("status") or "queued"),
        "step": str(job.get("step") or ""),
        "progress": int(job.get("progress") or 0),
        "created_by": str(job.get("created_by") or ""),
        "created_at": int(job.get("created_at") or 0),
        "updated_at": int(job.get("updated_at") or 0),
        "result_count": len(results),
        "query_interpretation": str(job.get("query_interpretation") or ""),
        "notes": str(job.get("notes") or ""),
        "error": str(job.get("error") or ""),
        "results": results[:declared.shown_results],
    }


def _named_search(surface_name: str, payload: dict, actor: str) -> tuple[SearchSurface, dict]:
    """The live search the payload names, on this surface (and project)."""
    declared = surface(surface_name)
    project = _project(declared, payload.get("project"), actor)
    search_id = str(payload.get("search_id") or "").strip()
    if not search_id:
        raise ValueError("semantic search id required")
    job = search_by_id(declared.name, search_id)
    if (not job or job.get("surface") != declared.name
            or (declared.project == "required" and str(job.get("project") or "") != project)):
        raise KeyError("semantic search not found")
    return declared, job


def list_searches(surface_name: str, actor: str = "", *, project: str = "",
                  mine_only: bool = False, include_search_id: str = "") -> dict:
    declared = surface(surface_name)
    actor = str(actor or "").strip()
    project_id = _project(declared, project, actor)
    if mine_only and not actor:
        raise PermissionError("Personal search history requires a caller")
    jobs = declared.store.recent(
        declared.name, project=project_id if declared.project == "required" else None,
        creator=actor if mine_only else None, include_search_id=include_search_id, limit=80,
    )
    return {"searches": [public_search(job) for job in jobs]}


def get_search(surface_name: str, search_id: str, actor: str = "") -> dict:
    job = search_by_id(surface_name, search_id)
    if not job or job.get("surface") != surface(surface_name).name:
        raise KeyError("semantic search not found")
    return public_search(job)


def start_search(surface_name: str, payload: dict, actor: str = "") -> dict:
    declared = surface(surface_name)
    actor = str(actor or "").strip()
    project = _project(declared, payload.get("project"), actor)
    query = str(payload.get("query") or "").strip()
    if not query:
        raise ValueError("query required")
    job = {
        "search_id": search_identity_backend.generate_search_id(),
        "search_kind": "semantic",
        "run_generation": 1,
        "execution_contract": CONTRACT,
        "surface": declared.name,
        "query": query,
        "status": "queued",
        "step": "queued",
        "progress": 0,
        "created_by": actor,
        "created_at": int(clock.utc_now().timestamp()),
        "updated_at": int(clock.utc_now().timestamp()),
        "result_count": 0,
        "results": [],
        "query_interpretation": "",
        "notes": "",
        "error": "",
    }
    if declared.project:
        job["project"] = project
    with declared.store.locked():
        declared.store.save(job)
    return public_search(start_task(job))


def refresh_search(surface_name: str, payload: dict, actor: str = "") -> dict:
    """Rank again under the same Search ID; an active run is only reported."""
    declared, job = _named_search(surface_name, payload, actor)
    if str(job.get("status") or "") in ACTIVE:
        return public_search(job)
    search_id = str(job["search_id"])
    generation = run_generation(job)
    patch = {
        "run_generation": generation + 1,
        "task_actor": actor or job.get("created_by",""),
        "execution_contract": CONTRACT,
        "message_id": "",
        "status": "queued",
        "step": "queued",
        "progress": 0,
        "error": "",
        "query_interpretation": "",
        "notes": "",
        "refreshed_at": int(clock.utc_now().timestamp()),
    }
    if declared.keeps_results:
        previous = job.get("results") if isinstance(job.get("results"), list) else []
        patch["refresh_skip_paper_ids"] = [
            str(item.get(declared.result_key) or "").strip() for item in previous
            if isinstance(item, dict) and str(item.get(declared.result_key) or "").strip()
        ]
    else:
        patch.update(results=[], result_count=0)
    try:
        queued = set_search(declared.name, search_id, patch, expected_generation=generation,
                            expected_status=(str(job.get("status") or ""),))
    except SearchRunSuperseded:
        current = search_by_id(declared.name, search_id)
        if not current:
            raise KeyError("semantic search not found")
        return public_search(current)
    return public_search(start_task(queued))


def delete_search(surface_name: str, payload: dict, actor: str = "") -> dict:
    declared, job = _named_search(surface_name, payload, actor)
    search_id = str(job["search_id"])
    declared.store.remove(job, actor)
    publish_projection_change("semantic-search", search_id, fields=["scope:" + declared.name])
    return {"ok": True, "search_id": search_id}


def search_view(search_id: str, *, actor: str, surfaces: tuple[str, ...]) -> dict:
    """A search of one of ``surfaces`` as a filter of a list: rank, score and reason per result."""
    stores: dict[str, SearchStore] = {}
    for name in surfaces:
        selected = surface(name).store
        stores.setdefault(selected.surface, selected)
    job = next((found for found in (store.get(search_id) for store in stores.values()) if found), None)
    if not str(actor or "").strip() or not job or job.get("surface") not in surfaces:
        raise KeyError("semantic search not found")
    declared = surface(job["surface"])
    result_map = {}
    for index, item in enumerate(job.get("results") if isinstance(job.get("results"), list) else []):
        result_id = str(item.get(declared.result_key) or "").strip() if isinstance(item, dict) else ""
        if not result_id or result_id in result_map:
            continue
        result_map[result_id] = {"rank": index + 1, "score": _score(item.get("score")),
                                 "reason": str(item.get("reason") or "").strip()}
    summary = {
        "search_id": str(job.get("search_id") or ""),
        "resource_scope": declared.name,
        "query": str(job.get("query") or ""),
        "status": str(job.get("status") or ""),
        "result_count": int(job.get("result_count") or 0),
        "query_interpretation": str(job.get("query_interpretation") or ""),
        "notes": str(job.get("notes") or ""),
        "error": str(job.get("error") or ""),
        "updated_at": int(job.get("updated_at") or 0),
    }
    return {"summary": summary, "result_map": result_map}


def _score(value: object) -> int:
    try:
        return max(0, min(100, int(float(value or 0))))
    except (TypeError, ValueError):
        return 0


def coerce_results(surface_name: str, parsed: dict, allowed_ids: set[str]) -> list[dict]:
    """The model's results that name an allowed candidate, once each, with a bounded score."""
    key = surface(surface_name).result_key
    results, seen = [], set()
    for item in parsed.get("results") if isinstance(parsed.get("results"), list) else []:
        result_id = str(item.get(key) or "").strip() if isinstance(item, dict) else ""
        if not result_id or result_id not in allowed_ids or result_id in seen:
            continue
        seen.add(result_id)
        results.append({key: result_id, "score": _score(item.get("score")),
                        "reason": str(item.get("reason") or "").strip()[:500]})
    return results


def _merge_results(surface_name: str, previous: list[dict], new: list[dict]) -> list[dict]:
    """Previous results first, then new ones for results not ranked before."""
    key = surface(surface_name).result_key
    merged, seen = [], set()
    for item in [*previous, *new]:
        result_id = str(item.get(key) or "").strip() if isinstance(item, dict) else ""
        if result_id and result_id not in seen:
            seen.add(result_id)
            merged.append(item)
    return merged


@dataclass(frozen=True)
class SearchRun:
    """The search domain accepts progress and outcomes for one immutable run."""

    created_by: str
    surface: str
    search_id: str
    run_generation: int

    @classmethod
    def from_job(cls, job):
        return cls(job["created_by"], job["surface"], job["search_id"], run_generation(job))

    def _update(self, patch, *, statuses=ACTIVE):
        return set_search(self.surface, self.search_id, patch, expected_generation=self.run_generation,
                          expected_status=statuses, expected_creator=self.created_by)

    def _progress(self, fields, *, message_id=None):
        store = surface(self.surface).store
        with store.locked():
            changed = store.progress(self, fields, message_id=message_id)
        if changed:
            publish_projection_change("semantic-search", self.search_id, fields=["scope:" + self.surface])

    def begin(self):
        self._progress({"step": "building authorized candidates", "progress": 10})

    def batch_progress(self, message_id, index, count, *, waiting=False):
        action = "waiting for" if waiting else "calling"
        self._progress({
            "observation_pending": waiting,
            "step": f"{action} System search service batch {index + 1}/{count}",
            "batch_count": count, "completed_batch_count": index,
            "progress": 15 + int(75 * index / count),
        }, message_id=message_id)

    def complete(self, *, snapshot, results, current_ids, interpretations, notes):
        declared = surface(self.surface)
        key = declared.result_key
        skipped = set(snapshot.get("refresh_skip_paper_ids") or []) if declared.keeps_results else set()
        input_ids = {row[key] for row in snapshot["catalog"]} - skipped
        ranked = coerce_results(self.surface, {"results": results}, input_ids & current_ids)
        if skipped:
            previous = [row for row in snapshot["previous_results"]
                        if isinstance(row, dict) and row.get(key) in current_ids]
            ranked = _merge_results(self.surface, previous, ranked)
        ranked.sort(key=lambda row: (-int(row.get("score") or 0), str(row.get(key) or "")))
        count = len(snapshot["prompts"])
        self._update({
            "status": "done", "step": "done", "progress": 100, "results": ranked,
            "result_count": len(ranked), "query_interpretation": "\n".join(dict.fromkeys(interpretations))[:1000],
            "notes": "\n".join(dict.fromkeys(notes))[:1000], "error": "", "batch_count": count,
            "completed_batch_count": count, "observation_pending": False, "refresh_skip_paper_ids": [],
        })

    def stop(self, error, *, cancelled, failure):
        status = "cancelled" if cancelled else "error"
        patch = {"status": status, "step": status, "progress": 100, "error": error[:2000],
                 "observation_pending": False}
        if failure is not None:
            patch["input_failure"] = failure
        self._update(patch)
        return status

    def finalization_failed(self, status, error, cause):
        self._update({"error": (error + f"; parent {status} finalization failed: {cause}")[:2000]},
                     statuses=(status,))

    def invocation_status(self, connection, *, lock=False):
        """Interpret the search head in the invocation transaction, without another RPC."""
        head = semantic_search_store.invocation_state(
            connection, self.created_by, self.surface, self.search_id, lock=lock)
        if head is None:
            return "deleted"
        if head["generation"] != self.run_generation:
            return "superseded"
        if head["state"] == "failed":
            return "failed"
        if head["state"] == "cancelled" or head["cancel_requested_at"]:
            return "cancelled"
        return head["state"]

    def stop_unprepared(self, connection, *, failed, error):
        """An early stop and plan reservation must serialize on the same search."""
        state = self.invocation_status(connection, lock=True)
        if state == "superseded":
            historical = semantic_search_store.historical_state(
                connection, self.created_by, self.surface, self.search_id, self.run_generation)
            return historical if historical in ("failed", "cancelled") else state
        if state in ("deleted", "failed", "cancelled"):
            return state
        if state == "succeeded":
            raise ValueError("Completed search has no unprepared invocation to terminate")
        terminal = "failed" if failed else "cancelled"
        semantic_search_store.terminate_task(connection, self.search_id, self.run_generation, terminal, error)
        return terminal


def execution_input(job, load_catalog, plan_prompts):
    """Freeze the complete input once. On replay keep the original catalog and prompts."""
    declared = surface(job["surface"])
    identity = {field: job[field] for field in ("search_id", "created_by", "surface", "run_generation")}

    def build():
        catalog = load_catalog()
        skipped = set(job.get("refresh_skip_paper_ids") or []) if declared.keeps_results else set()
        candidates = [row for row in catalog if row[declared.result_key] not in skipped]
        return {"identity": identity, "catalog": catalog, "prompts": plan_prompts(job, candidates),
                "refresh_skip_paper_ids": sorted(skipped), "previous_results": job.get("results") or []}

    return semantic_search_store.run_input(job["search_id"], identity, build)


def frozen_prompts(identity):
    """Diagnostics may read historical input, never rebuild it or substitute the latest."""
    payload = semantic_search_store.stored_run_input(identity["search_id"], identity["run_generation"])
    if payload is None or (payload.get("identity") or {}).get("run_generation") != identity["run_generation"]:
        return None
    if payload["identity"] != identity:
        raise ValueError("snapshot identity mismatch")
    if payload.get("prompts") is None and isinstance(payload.get("prompt"), str):
        return [payload["prompt"]]
    return payload["prompts"]


def start_task(job):
    """Prompt local execution after admission when called by the owning service."""
    from management_common.tasks.runtime import advance
    from .semantic_search_storage import KIND, task_id
    advance(KIND, task_id(job['search_id'], run_generation(job)))
    return job
