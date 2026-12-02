"""Active execution counts and atomic installation links used by rollout."""
import os
from pathlib import Path
import sys

from management_common.directory.links import create_windows_junction as _windows_junction
from management_common.portal.database import portal_database


def _link(path: Path, target: Path) -> None:
    if sys.platform == "win32":
        _windows_link(path, target)
        return
    if path.exists() and not path.is_symlink():
        raise RuntimeError(f"Refusing to replace non-symlink runtime: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.unlink(missing_ok=True)
        temporary.symlink_to(target)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)



def _remove_windows_link(path: Path) -> None:
    if path.is_junction():
        path.rmdir()
    elif path.is_symlink():
        path.unlink()
    elif path.exists():
        raise RuntimeError(f"Refusing to replace non-junction runtime: {path}")


def _windows_link(path: Path, target: Path) -> None:
    if path.exists() and not (path.is_junction() or path.is_symlink()):
        raise RuntimeError(f"Refusing to replace non-junction runtime: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    backup = path.with_name(f".{path.name}.{os.getpid()}.old")
    if temporary.exists() or temporary.is_junction() or backup.exists() or backup.is_junction():
        raise RuntimeError("Stale runtime activation path requires inspection")
    _windows_junction(temporary, target)
    moved = False
    try:
        if path.exists() or path.is_junction() or path.is_symlink():
            path.rename(backup)
            moved = True
        try:
            temporary.rename(path)
        except Exception:
            if moved:
                backup.rename(path)
                moved = False
            raise
        if moved:
            _remove_windows_link(backup)
    finally:
        _remove_windows_link(temporary)


def _active_executions(provider: str, route: str = "", *, account_id: str = "") -> int:
    database = portal_database(schema="execution_runtime")
    try:
        # Older requests with no explicit route may use the account being drained.
        route_filter = (" AND COALESCE(NULLIF(request_json "
                        "#>> '{session,backend_route_id}',''), %s) = ANY(%s)") if route else ""
        with database.transaction() as connection:
            row = connection.execute(
                "SELECT count(*) AS total FROM executions WHERE "
                "(status IN ('claimed', 'running') OR (status='queued' AND "
                "(checkpoint_json->>'turn_id' IS NOT NULL "
                "OR checkpoint_json ? 'abandoned'))) "
                "AND request_json->>'provider' = %s" + route_filter,
                (provider, route, [route, account_id or route]) if route else (provider,),
            ).fetchone()
            return int(row["total"])
    finally:
        database.close()
