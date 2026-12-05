"""Read the local and cloud success timestamps reported by the daily backup jobs."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from management_common.clock import utc_now
from management_common.instance.manifest import load
from management_common.site.config import read_site_config

_MAX_DOCUMENT_BYTES = 2 * 1024 * 1024


def _status(path: Path) -> dict:
    try:
        with path.open("rb") as source:
            data = source.read(_MAX_DOCUMENT_BYTES + 1)
        if len(data) <= _MAX_DOCUMENT_BYTES:
            record = json.loads(data.decode("utf-8"))
            if isinstance(record, dict):
                return record
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def _copy(timestamp, now):
    try:
        instant = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        instant = instant.replace(tzinfo=instant.tzinfo or timezone.utc).astimezone(timezone.utc)
    except (AttributeError, TypeError, ValueError, OverflowError):
        return {"last_success_at": "", "status": "missing"}
    return {
        "last_success_at": instant.isoformat().replace("+00:00", "Z"),
        "status": "stale" if now - instant > timedelta(days=2) else "healthy",
    }


def _daily_copies(path, now):
    record = _status(path)
    return {
        "local": _copy(record.get("last_success_at"), now),
        "cloud": _copy(record.get("last_upload_success_at"), now),
    }


def restore_guide():
    config = read_site_config().get("deployment", {}).get("backup", {})
    resource_id = config.get("restore_guide_resource_id", "")
    if not isinstance(resource_id, str) or (resource_id and not re.fullmatch(r"[a-z][a-z0-9_]*_[0-9a-f]{12}", resource_id)):
        raise ValueError("deployment.backup.restore_guide_resource_id must be a Resource ID")
    return {"resource_id": resource_id, "title": "Resource 系统恢复顺序",
            "url": f"/resource/knowledge?item={resource_id}" if resource_id else ""}


def get_overview(actor: str) -> dict:
    root = load().root
    now = utc_now()
    return {
        "schema": "tfi.resource-backup-overview.v2",
        "generated_at": now.isoformat().replace("+00:00", "Z"),
        "daily_dump": _daily_copies(root / "database-dump-status.json", now),
        "daily_files": _daily_copies(root / "file-backup-status.json", now),
        "restore_guide": restore_guide(),
    }
