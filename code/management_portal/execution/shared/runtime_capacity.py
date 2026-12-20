"""Read local capacity without running work or changing scheduling policy.

Database usage counts all client backends on the shared PostgreSQL instance,
including this observation, against the slots available without reserved-slot
privileges. Disk usage measures unavailable bytes (total minus available free).
Execution counts are for the connected ExecutionService: queued includes quota,
dispatch-interval and binding waits; it is not a count of runnable requests.
"""
from __future__ import annotations
from management_common.clock import utc_now

from contextlib import closing
import logging
from pathlib import Path
import shutil
from typing import Any

from management_common.portal.database import portal_database
from management_portal.execution import get_execution_service


SCHEMA = "tfi.runtime-capacity"


def disk_paths():
    from management_common.instance.manifest import load, AREAS
    instance = load()
    return (str(instance.root), *(str(instance.area(area)) for area in AREAS))


def _count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("invalid capacity count")
    return value


def _partition(row, *fields):
    counts = {key: _count(row[key]) for key in fields}
    # Include unrecognised clients and states hidden from the observing role.
    counts["other"] = _count(row["connections"] - sum(counts.values()))
    return counts


def _database_capacity() -> dict[str, Any]:
    # Reuse the existing Web owner schema and release the database handle as
    # well as its checkout, including when acquisition or the query fails.
    with closing(portal_database(schema="web_instructions", max_size=1)) as database:
        with database.read() as connection:
            # Names describe a connection's purpose, not whether it holds a
            # lock. Reduce lock requests to one row per backend before joining
            # so that multiple locks never inflate the slot count. No backend
            # identifiers, application names or query text leave PostgreSQL.
            row = connection.execute("""
                WITH clients AS MATERIALIZED (
                    SELECT pid, state,
                           CASE WHEN application_name = 'portal-state-listener' THEN 'listener'
                                ELSE substring(application_name FROM '^tfi:[^:]+:(pool|read|advisory):[0-9]+$')
                           END AS purpose
                    FROM pg_catalog.pg_stat_activity
                    WHERE backend_type = 'client backend'
                ), locks AS (
                    SELECT pid,
                           bool_or(granted AND locktype = 'advisory') AS holds_advisory,
                           bool_or(NOT granted) AS waiting,
                           bool_or(NOT granted AND locktype = 'advisory') AS waiting_advisory
                    FROM pg_catalog.pg_locks
                    WHERE locktype = 'advisory' OR NOT granted
                    GROUP BY pid
                )
                SELECT COUNT(*)::bigint AS connections,
                       current_setting('max_connections')::integer AS max_connections,
                       current_setting('superuser_reserved_connections')::integer
                         + current_setting('reserved_connections')::integer
                         AS reserved_connections,
                       count(*) FILTER (WHERE purpose = 'pool') AS pool,
                       count(*) FILTER (WHERE purpose = 'read') AS read,
                       count(*) FILTER (WHERE purpose = 'listener') AS listener,
                       count(*) FILTER (WHERE purpose = 'advisory') AS advisory,
                       count(*) FILTER (WHERE state = 'active') AS active,
                       count(*) FILTER (WHERE state = 'idle') AS idle,
                       count(*) FILTER (WHERE state IN ('idle in transaction',
                                                       'idle in transaction (aborted)')) AS idle_in_transaction,
                       count(*) FILTER (WHERE state = 'idle' AND purpose = 'pool') AS idle_pool,
                       count(*) FILTER (WHERE state = 'idle' AND purpose = 'read') AS idle_read,
                       count(*) FILTER (WHERE holds_advisory) AS advisory_holders,
                       count(*) FILTER (WHERE holds_advisory AND state = 'idle') AS idle_advisory_holders,
                       count(*) FILTER (WHERE waiting) AS waiters,
                       count(*) FILTER (WHERE waiting_advisory) AS advisory_waiters
                FROM clients LEFT JOIN locks USING (pid)
            """).fetchone()
    connections = _count(row["connections"])
    maximum = _count(row["max_connections"])
    reserved = _count(row["reserved_connections"])
    usable = maximum - reserved
    if usable <= 0:
        raise ValueError("no ordinary database connection slots")
    return {
        "status": "ok", "connections": connections,
        "max_connections": maximum, "reserved_connections": reserved,
        "usable_connections": usable,
        # Do not clamp: reserved-slot clients can take usage over 100%.
        "used_percent": round(connections * 100.0 / usable, 2),
        "by_role": _partition(row, "pool", "read", "listener", "advisory"),
        "by_state": _partition(row, "active", "idle", "idle_in_transaction"),
        "idle_pool": _count(row["idle_pool"]),
        "idle_read": _count(row["idle_read"]),
        "locks": {key: _count(row[key]) for key in (
            "advisory_holders", "idle_advisory_holders", "waiters", "advisory_waiters"
        )},
    }


def _disk_capacity() -> dict[str, Any]:
    filesystems = []
    seen = set()
    for name in disk_paths():
        path = Path(name)
        try:
            device = path.stat().st_dev
        except FileNotFoundError:
            continue
        if device in seen:
            continue
        usage = shutil.disk_usage(path)
        total, free = _count(usage.total), _count(usage.free)
        if total == 0 or free > total:
            raise ValueError("invalid filesystem capacity")
        filesystems.append({
            "key": f"device:{device}", "path": name,
            "total_bytes": total, "free_bytes": free,
            "used_percent": round((total - free) * 100.0 / total, 2),
        })
        seen.add(device)
    if not filesystems:
        raise ValueError("no monitored filesystem")
    from ...runtime.shared_storage_observation import observe_shared_storage
    try:
        shared = observe_shared_storage()
    except Exception as exc:
        logging.getLogger(__name__).warning("Shared storage survey unavailable (%s)", type(exc).__name__)
        shared = {"status": "unavailable", "devices": [], "errors": []}
    return {"status": "ok", "filesystems": filesystems, "shared_dependencies": shared}


def _execution_capacity() -> dict[str, Any]:
    health = get_execution_service().health()
    scheduler = health["scheduler"]
    if health.get("ok") is not True or scheduler.get("ok") is not True:
        raise ValueError("execution health unavailable")
    return {
        "status": "ok",
        "queued_count": _count(scheduler["status_counts"].get("queued", 0)),
        "active_count": _count(scheduler["active_count"]),
        # A partition's default limit is not the service-wide capacity.
        "max_concurrency": _count(scheduler["total_capacity"]),
    }


def runtime_capacity(*, include_disks: bool = True) -> dict[str, Any]:
    """Collect independent observations; errors never contain source diagnostics."""
    capacity: dict[str, Any] = {
        "schema": SCHEMA,
        "observed_at": utc_now().isoformat().replace("+00:00", "Z"),
    }
    for name, read in (
        ("database", _database_capacity),
        ("disks", _disk_capacity),
        ("execution_queue", _execution_capacity),
    ):
        if name == "disks" and not include_disks:
            capacity[name] = {"status": "skipped"}
            continue
        try:
            capacity[name] = read()
        except Exception as exc:
            logging.getLogger(__name__).warning("Runtime capacity %s unavailable (%s)", name, type(exc).__name__)
            capacity[name] = {"status": "unavailable", "code": f"{name}_unavailable"}
    return capacity
