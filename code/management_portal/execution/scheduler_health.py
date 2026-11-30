"""The scheduler health report."""
from __future__ import annotations

import time
from typing import Any

from management_common.terminal_status import TERMINAL_STATUS_SQL
from management_common.database_time import epoch_seconds, iso_time
from management_common.location_records import located_record

from .scheduler_capacity import ActiveRequests, SHARED_CAPACITY_KEY, SchedulerCapacity
from .scheduler_changes import SchedulerChanges
from .scheduler_quota import SchedulerQuota
from .scheduler_rows import ACTIVE_STATUSES
from .scheduler_workers import WorkerRegistry


SCHEDULER_SCHEMA = "tfi.execution-scheduler.v10"


class SchedulerHealth:
    """Counts, capacity and quota state of the scheduler at a glance."""

    def __init__(self, database: Any, *, changes: SchedulerChanges, capacity: SchedulerCapacity,
                 quota: SchedulerQuota, workers: WorkerRegistry) -> None:
        self.database = database
        self.changes = changes
        self.capacity = capacity
        self.quota = quota
        self.workers = workers
        # Separate membership from claims' active-only memo, using the same
        # row-version reader. Health includes queued work and cancel intent.
        self.requests = ActiveRequests()

    def health(self) -> dict[str, Any]:
        maintenance = self.workers.maintenance_result()
        with self.changes.connect() as connection:
            counts = {
                str(row["status"]): int(row["count"])
                for row in connection.execute(
                    """
                    SELECT status, COUNT(*) AS count
                    FROM executions
                    GROUP BY status
                    """
                ).fetchall()
            }
            unacknowledged_terminal = connection.execute(
                f"""
                SELECT COUNT(*) AS count, MIN(updated_at) AS oldest_updated_at
                FROM executions
                WHERE status IN {TERMINAL_STATUS_SQL}
                  AND acknowledged_at IS NULL
                """
            ).fetchone()
            workers = [
                {
                    "worker_id": str(row["worker_id"]),
                    "build_id": str(row["build_id"]),
                    "state": str(row["state"]),
                    "capabilities": located_record(row["capabilities_json"]),
                    "pid": int(row["pid"]),
                    "heartbeat_at": (epoch_seconds(row["heartbeat_at"]) or 0.0),
                }
                for row in connection.execute(
                    """
                    SELECT worker_id, build_id, state,
                           capabilities_json, pid, heartbeat_at
                    FROM execution_workers
                    ORDER BY worker_id
                    """
                ).fetchall()
            ]
            configuration = self.capacity.configuration(connection)
            capacity_counts = {
                key: {"active_count": 0, "queued_count": 0}
                for key in {
                    SHARED_CAPACITY_KEY,
                    *configuration.defaults,
                    *configuration.settings,
                }
            }
            for status, request in self.requests.health_requests(connection):
                capacity_key = self.capacity.capacity_key(request)
                partition = capacity_counts.setdefault(
                    capacity_key,
                    {"active_count": 0, "queued_count": 0},
                )
                if status in ACTIVE_STATUSES:
                    partition["active_count"] += 1
                else:
                    partition["queued_count"] += 1
            dispatch_partitions = {
                str(row["capacity_key"]): {
                    "last_dispatched_at": (epoch_seconds(row["last_dispatched_at"]) or 0.0),
                    "next_dispatch_at": (epoch_seconds(row["next_dispatch_at"]) or 0.0),
                    "interval_seconds": float(row["interval_seconds"]),
                    "remaining_seconds": max(
                        0.0,
                        (epoch_seconds(row["next_dispatch_at"]) or 0.0) - time.time(),
                    ),
                }
                for row in connection.execute(
                    """
                    SELECT capacity_key, last_dispatched_at,
                           next_dispatch_at, interval_seconds
                    FROM capacity_dispatch_state
                    ORDER BY capacity_key
                    """
                ).fetchall()
            }
            quota_keys = set(capacity_counts) & self.quota.quota_capacity_keys
            quota_states, _ = self.quota.quota_states(
                connection, quota_keys, set(), now=time.time(),
            )
            account_quotas = quota_states if self.quota.quota_reserve_enabled else {}
            thresholds = {key: state["close_threshold"] for key, state in quota_states.items()}
            limits = {key: configuration.limit(key) for key in capacity_counts}
            intervals = {key: configuration.interval_range(key) for key in capacity_counts}
        capacity_partitions = {
            key: {
                "quota_reserve": account_quotas.get(key, {}),
                "close_threshold": thresholds.get(key),
                "allow_credits": quota_states.get(key, {}).get("allow_credits", False),
                "credits_supported": quota_states.get(key, {}).get("credits_supported", False),
                "limit": limits[key],
                "dispatch_interval_min_seconds": (
                    intervals[key][0]
                ),
                "dispatch_interval_max_seconds": (
                    intervals[key][1]
                ),
                **values,
            }
            for key, values in sorted(capacity_counts.items())
        }
        return {
            "ok": True,
            "schema": SCHEDULER_SCHEMA,
            "database": self.database.display_name,
            "default_partition_limit": self.capacity.max_concurrency,
            "capacity_partitions": capacity_partitions,
            "dispatch_interval": {
                "min_seconds": self.capacity.dispatch_interval_min_seconds,
                "max_seconds": self.capacity.dispatch_interval_max_seconds,
                "partitions": dispatch_partitions,
            },
            "total_capacity": sum(
                partition["limit"]
                for partition in capacity_partitions.values()
            ),
            "active_count": sum(counts.get(status, 0) for status in ACTIVE_STATUSES),
            "status_counts": counts,
            "unacknowledged_terminal_count": int(
                unacknowledged_terminal["count"] if unacknowledged_terminal else 0
            ),
            "oldest_unacknowledged_terminal_at": iso_time(
                unacknowledged_terminal["oldest_updated_at"] if unacknowledged_terminal else None
            ) or "",
            "workers": workers,
            "expired_worker_registrations": maintenance[
                "expired_worker_registrations"
            ],
            "recovered_expired_leases": maintenance[
                "recovered_expired_leases"
            ],
            "rebased_dispatch_windows": maintenance["rebased_dispatch_windows"],
            "rebased_actor_dispatches": maintenance["rebased_actor_dispatches"],
        }
