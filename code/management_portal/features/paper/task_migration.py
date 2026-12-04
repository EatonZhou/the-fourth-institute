"""Offline Paper task inventory. Stop writers and scanners before --apply."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from management_common.instance.locations import located_path
from ...resources.business_tasks_store import database as task_database
from ...resources.registry_store import get_registry_store
from . import state_store as store
from .figures import _figures_json_path, _read_figure_extraction_metadata
from .store import PAPER_STORE, _manifest_matches_paper_address
from . import ccf_enrichment
from .records import _slugify
from .task_queue import ACTIVE, enqueue


def active_entries(figures):
    for figure in figures:
        if figure.get("explanation_status") in {"queued", "running"}:
            yield figure, None
        for item in figure.get("generated") or []:
            if item.get("status") in {"queued", "running"}:
                yield figure, item


def registered_figures(paper_id, registration):
    if not registration:
        return None, []
    root = Path(located_path(registration["directories"][0]["path"]))
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if not _manifest_matches_paper_address(manifest, paper_id):
        raise ValueError(f"Figure package owner mismatch: {paper_id}")
    paper = {"id": paper_id, "_store_root": str(root), "_files": manifest.get("files") or {},
             "created_by": (manifest.get("source") or {}).get("created_by", "")}
    path = _figures_json_path(paper)
    if path is None:
        raise ValueError(f"Invalid figure artifact location: {paper_id}")
    figures = _read_figure_extraction_metadata(path, missing_ok=True)
    if any(f.get("paper_id") and f["paper_id"] != paper_id for f in figures):
        raise ValueError(f"Figure metadata owner mismatch: {paper_id}")
    return paper, figures


def pending():
    for table, kind in (("deep_read_jobs", "deep-read"), ("exp_jobs", "exp"),
                        ("review_jobs", "review"), ("collector_jobs", "collection")):
        where = "status IN ('queued','running')"
        if table == "exp_jobs":
            where += " AND NOT COALESCE(usage ? 'adoption', FALSE)"
        if table == "collector_jobs":
            where += " AND NOT COALESCE(deleted, FALSE)"
        with store.database().read() as db:
            rows = db.execute(f"SELECT job_id,created_at FROM {table} WHERE {where}").fetchall()
        for row in rows:
            yield kind, row[0], {}, row[1].timestamp() if row[1] else 0
    with store.database().read() as db:
        translations = db.execute("""SELECT t.task_id,d.started_at FROM reader_translation_tasks t
            LEFT JOIN reader_translation_delivery d USING(task_id) WHERE t.status IN ('running','queued')""").fetchall()
    for row in translations:
        yield "translation", row[0], {"legacy": True}, row[1].timestamp() if row[1] else 0
    drafts = PAPER_STORE.root / "_incoming" / "registration-drafts"
    for path in drafts.glob("paper-upload-*/draft.json"):
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError("Unexpected registration draft symlink")
        draft = json.loads(path.read_text(encoding="utf-8"))
        if draft.get("status") in ACTIVE and draft.get("upload_id") == path.parent.name:
            yield "registration-draft", path.parent.name, {"legacy": True}, draft.get("created_at") or 0
    for path in ccf_enrichment.CCF_ENRICHMENT_CACHE_ROOT.glob("*.json"):
        if path.is_symlink():
            raise ValueError("Unexpected enrichment cache symlink")
        entry = json.loads(path.read_text(encoding="utf-8"))
        if entry.get("status") not in {"pending", "running", "web_pending"}:
            continue
        task = entry.get("business_task_id") or ""
        if task.startswith("ccf-"):
            continue
        payload = {"cache_name": path.name, "previous_id": task, "legacy": True}
        yield "ccf", "legacy-" + path.stem, payload, entry.get("started_at") or 0
    _, owners = get_registry_store().readonly_snapshot("paper")
    for paper_id, owner in owners.items():
        paper, figures = registered_figures(paper_id, owner)
        root = Path(paper["_store_root"])
        for path in (root / "runs").glob("*.json"):
            if path.is_symlink() or path.parent.is_symlink():
                raise ValueError(f"Unexpected Paper run link: {paper_id}")
            job = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(job, dict):
                continue  # As in the Paper run reader, only JSON objects are run records.
            kind = job.get("kind")
            if kind not in {"summary", "assets"} or job.get("status") not in ACTIVE or job.get("durable_task"):
                continue
            if (job.get("paper_id", paper_id) != paper_id or not job.get("job_id")
                    or path.name != _slugify(job["job_id"]) + ".json"):
                raise ValueError(f"Paper run identity mismatch: {paper_id}")
            payload = {"paper_id": paper_id, "job_id": job["job_id"], "legacy": True}
            if kind == "assets":
                payload["attempt_id"] = job.get("attempt_id")
            identity = hashlib.sha256(json.dumps([paper_id, job["job_id"]]).encode()).hexdigest()
            yield kind, "legacy-" + identity, payload, job.get("queued_at") or job.get("started_at") or 0
        for figure, item in active_entries(figures):
            entry = item or figure
            if entry.get("task_id"):
                continue
            payload = {"paper_id": paper_id, "figure_id": figure["figure_id"],
                       "generated_id": item["generated_id"] if item else "", "legacy": True}
            identity = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
            yield "figure", "legacy-" + identity, payload, entry.get("created_at") or entry.get("explain_requested_at") or 0


def verify():
    states = Counter()
    with task_database().read() as connection:
        for kind, identity, _, _ in pending():
            row = connection.execute("SELECT state FROM tasks WHERE kind=%s AND task_id=%s",
                                     ("paper-" + kind, identity)).fetchone()
            states[row[0] if row else "missing"] += 1
    return dict(states)


def migrate(*, apply=False):
    candidates = Counter()
    inserted = Counter()
    for kind, identity, payload, timestamp in pending():
        candidates[kind] += 1
        if apply:
            with task_database().transaction() as connection:
                # This offline migration only fills gaps. Live admission already
                # recorded the original actor, lifecycle and deadline for this ID.
                existing = connection.execute(
                    "SELECT 1 FROM tasks WHERE kind=%s AND task_id=%s", ("paper-" + kind, identity)
                ).fetchone()
                if existing:
                    continue
                if enqueue(kind, identity, payload, connection=connection, created_at=timestamp):
                    inserted[kind] += 1
    return {"apply": apply, "candidates": dict(candidates), "inserted": dict(inserted)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    result = verify() if args.verify else migrate(apply=args.apply)
    print(json.dumps(result))
    if args.verify and any(result.get(key) for key in ("missing", "failed", "succeeded")):
        raise SystemExit(1)
