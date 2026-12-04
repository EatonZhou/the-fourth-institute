"""Active figure file index and offline backfill from registered package owners."""
import argparse
import json
from pathlib import Path

from management_common.instance.locations import located_path
from ...resources.registry_store import get_registry_store
from . import state_store as store
from .figures import _figures_json_path, _read_figure_extraction_metadata
from .store import _manifest_matches_paper_address


def active_entries(figures):
    for figure in figures:
        if figure.get("explanation_status") in {"queued", "running"}:
            yield figure, None
        for item in figure.get("generated") or []:
            if item.get("status") in {"queued", "running"}:
                yield figure, item


def mark_active(paper_id, active):
    with store.database().transaction() as connection:
        if active:
            connection.execute("INSERT INTO active_figure_papers VALUES (%s) ON CONFLICT DO NOTHING", (paper_id,))
        else:
            connection.execute("DELETE FROM active_figure_papers WHERE paper_id=%s", (paper_id,))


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


def migrate(*, apply=False):
    """Run with figure writers stopped. Resolve current owners again on every invocation."""
    _, owners = get_registry_store().readonly_snapshot("paper")
    expected = {pid for pid, owner in owners.items() if any(active_entries(registered_figures(pid, owner)[1]))}
    with store.database().read() as connection:
        present = connection.execute("SELECT to_regclass('active_figure_papers')").fetchone()[0]
        actual = {row[0] for row in connection.execute("SELECT paper_id FROM active_figure_papers")} if present else set()
    added, removed = sorted(expected - actual), sorted(actual - expected)
    if apply:
        with store.database().transaction() as connection:
            connection.execute("CREATE TABLE IF NOT EXISTS active_figure_papers (paper_id TEXT PRIMARY KEY)")
            for paper_id in added:
                mark_active(paper_id, True)
            for paper_id in removed:
                mark_active(paper_id, False)
    return {"owners": len(owners), "active": len(expected), "add": added, "remove": removed, "apply": apply}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    print(json.dumps(migrate(apply=parser.parse_args().apply)))
