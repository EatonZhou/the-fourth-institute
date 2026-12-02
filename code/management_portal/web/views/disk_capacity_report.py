"""Convert df and lsblk observations into capacity rows for the status view."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from ...society_service.shared.capacity_alerts import DISK_THRESHOLDS

DISK_WARN_USED_PERCENT = float(os.getenv("AGENT_STATUS_DISK_WARN_USED_PERCENT", "85"))
DISK_CRITICAL_USED_PERCENT = float(os.getenv("AGENT_STATUS_DISK_CRITICAL_USED_PERCENT", "92"))


def parse_df_output(text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    current_path = ""
    for raw_line in str(text or "").splitlines():
        if raw_line.startswith("\x1fPORTAL_PATH\t"):
            current_path = raw_line.split("\t", 1)[1].strip()
            continue
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("Filesystem ") or line.startswith("Filesystem\t"):
            continue
        parts = line.split(None, 6)
        if len(parts) < 7:
            continue
        filesystem, fs_type, size, used, available, capacity, mountpoint = parts
        try:
            size_bytes = int(size)
            used_bytes = int(used)
            available_bytes = int(available)
        except ValueError:  # the fields of a split line are strings
            continue
        try:
            used_percent = float(str(capacity).strip().rstrip("%"))
        except ValueError:
            used_percent = (used_bytes / size_bytes * 100) if size_bytes > 0 else 0.0
        if used_percent >= DISK_CRITICAL_USED_PERCENT:
            status = "critical"
        elif used_percent >= DISK_WARN_USED_PERCENT:
            status = "warn"
        else:
            status = "ok"
        rows.append({
            "path": current_path or mountpoint,
            "filesystem": filesystem,
            "fstype": fs_type,
            "mount": mountpoint,
            "size_bytes": size_bytes,
            "used_bytes": used_bytes,
            "available_bytes": available_bytes,
            "used_percent": round(used_percent, 1),
            "status": status,
        })
    return rows


def _disk_mounts(devices):
    """Identify mounted volumes by their backing disk, including partitions and LVM."""
    mounts = {}
    def visit(node, medium, disk=None):
        if node["type"] == "disk":
            disk = (node.get("wwn") or node["name"], node["name"])
            medium = None if Path(node["name"]).name.startswith(("zram", "ram")) else {
                "0": "SSD", "1": "HDD", "False": "SSD", "True": "HDD",
            }.get(str(node.get("rota")))
        mount = node.get("mountpoint")
        if medium and mount and mount.startswith("/"):
            # A volume backed by both media must warn at the earlier threshold.
            entry = mounts.setdefault(mount, [node.get("uuid") or node["name"], medium, set()])
            if medium == "SSD":
                entry[1] = medium
            entry[2].add(disk)
        for child in node.get("children", []):
            visit(child, medium, disk)
    for node in devices:
        visit(node, None)
    return mounts


def typed_df_rows(inventory, report):
    mounts = _disk_mounts(json.loads(inventory)["blockdevices"])
    rows = parse_df_output(report)
    for row in rows:
        if row["mount"] in mounts:
            key, medium, disks = mounts[row["mount"]]
            limit = DISK_THRESHOLDS[medium]
            level = "ok"
            if row["used_percent"] > limit:
                level = "critical" if row["used_percent"] >= DISK_CRITICAL_USED_PERCENT else "warn"
            row.update(disk_ids=[d[0] for d in sorted(disks)], disk_names=[d[1] for d in sorted(disks)],
                       key=key, medium=medium, warning_percent=limit, status=level)
    return rows


def collapse_df_rows_by_mount(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_volume: dict[str, dict[str, Any]] = {}
    path_order: dict[str, list[str]] = {}
    mount_order: dict[str, list[str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        mount = str(row.get("mount") or row.get("path") or "").strip()
        if not mount:
            continue
        key = "|".join([
            str(row.get("filesystem") or ""),
            str(row.get("fstype") or ""),
            str(row.get("size_bytes") or ""),
        ]) or mount
        path = str(row.get("path") or "").strip()
        if key not in by_volume:
            item = dict(row)
            item["path"] = mount
            by_volume[key] = item
            path_order[key] = []
            mount_order[key] = []
        elif mount == "/" and str(by_volume[key].get("mount") or "") != "/":
            item = dict(row)
            item["path"] = mount
            by_volume[key].update(item)
        if path and path not in path_order[key]:
            path_order[key].append(path)
        if mount and mount not in mount_order[key]:
            mount_order[key].append(mount)
    out: list[dict[str, Any]] = []
    for key, item in by_volume.items():
        paths = path_order.get(key) or []
        mounts = sorted(mount_order.get(key) or [], key=lambda value: (value != "/", len(value), value))
        item["paths"] = paths
        item["watched_paths"] = paths
        item["mounts"] = mounts
        item["volume_label"] = str(item.get("filesystem") or item.get("mount") or item.get("path") or "")
        out.append(item)
    out.sort(key=lambda item: str(item.get("volume_label") or item.get("mount") or item.get("path") or ""))
    return out
