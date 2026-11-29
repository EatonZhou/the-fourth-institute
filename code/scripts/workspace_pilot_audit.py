"""Report findings for explicitly selected pilot Workspace IDs."""
import argparse
import json
from pathlib import Path
import stat

from management_portal.resources.workspace_store import get_workspace_store
from management_portal.society_service import resident_catalog
from management_portal.workspace_seed import WORKSPACE_QUOTAS


def allocated_bytes(root):
    root_stat = root.lstat()
    if not stat.S_ISDIR(root_stat.st_mode):
        raise ValueError(f"Expected a workspace directory at {root}")
    seen = set()
    pending = [root]
    total = 0
    while pending:
        path = pending.pop()
        info = path.lstat()
        key = (info.st_dev, info.st_ino)
        if info.st_dev != root_stat.st_dev or key in seen:
            continue
        seen.add(key)
        total += info.st_blocks * 512
        if stat.S_ISDIR(info.st_mode):
            pending.extend(path.iterdir())
    return total


def audit(workspace_ids):
    rows = get_workspace_store().rows(workspace_ids)
    state = resident_catalog.get_catalog().state_store
    residents = {r["resident_id"]: r for r in state.all_residents() if not r.get("deleted_at")}
    leaders = {lineage["lineage_id"]: lineage.get("leader_resident_id") for lineage in state.all_lineages()}
    report = []
    for wid in dict.fromkeys(workspace_ids):
        row = rows.get(wid)
        if not row:
            raise ValueError(f"Unknown or inactive workspace: {wid}")
        root = Path(row["path"])
        owner = row["owner_id"]
        users = sorted(rid for rid, r in residents.items() if r.get("owned_workspace_id") == wid
                       or any(b["workspace_id"] == wid for b in r.get("workspace_bindings", [])))
        if owner in residents:
            role, team = "Resident", residents[owner]["lineage_id"]
        elif owner in leaders:
            role, team = "Lineage", owner
        else:
            role, team = ("Independent" if owner == wid else "Project"), None
        normal, peak, _ = WORKSPACE_QUOTAS[role]
        issues = [] if users else ["zero_bindings"]
        usage = None
        try:
            usage = allocated_bytes(root)
            for name, check in (("HDD", Path.is_dir), ("README.md", Path.is_file)):
                entry = root / name
                if entry.is_symlink() or not check(entry):
                    issues.append(f"invalid:{name}")
            layouts = {
                "Project": ({"agents", "knowledge_base", "workspace"}, {"summary.md"}),
                "Lineage": ({"residents", "runtime", "workspace"}, {"LINEAGE.md", "README.md"}),
                "Resident": ({"workspace", "runtime"}, {"resident.md", "workspaces.md"}),
            }
            if role in layouts:
                directories, files = layouts[role]
                entries = {entry.name: entry for entry in root.parent.iterdir()}
                for name, entry in entries.items():
                    if entry.is_symlink() or not (
                        name in directories and entry.is_dir() or name in files and entry.is_file()
                    ):
                        issues.append(f"unexpected:{name}")
                issues.extend(f"missing:{name}" for name in (directories | files) - entries.keys())
            if usage > peak * 1024**3:
                issues.append("ssd_peak_exceeded")
            elif usage > normal * 1024**3:
                issues.append("review_acceleration_period")
        except (OSError, ValueError) as error:
            issues.append(f"scan_error:{error}")
        recipients = ["all_admin_mailboxes"] if not users else [leaders[team]] if leaders.get(team) else users
        report.append(dict(workspace_id=wid, role=role, path=str(root), allocated_bytes=usage,
                           bindings=users, findings=sorted(issues), notify=recipients if issues else []))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace_id", nargs="+")
    print(json.dumps(audit(parser.parse_args().workspace_id), ensure_ascii=False, indent=2))
