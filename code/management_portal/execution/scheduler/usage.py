"""Token usage: normalized Provider usage and the hourly ledger per account and Resident."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from management_common.portal.database import _database_schema
from management_common.database.time import decode_times, instant, iso_time

from ..contracts import TOKEN_USAGE_KEYS, execution_timestamp
from ..usage.normalization import (
    merge_normalized_usage, normalize_token_usage, remaining_normalized_usage as remaining_normalized_usage,
)
from .changes import SchedulerChanges
from .rows import ACTIVE_STATUSES, assert_owner, compact_json, json_object


TOKEN_USAGE_SCHEMA = "tfi.execution-token-usage"
RESIDENT_ID_RE = re.compile(r"^resident_[0-9a-f]{12}$")


def _usage_bucket_hour(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("token usage timestamp is invalid") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (
        parsed.astimezone(timezone.utc)
        .replace(minute=0, second=0, microsecond=0)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _usage_resident_id(request: dict[str, Any]) -> str:
    """The Resident that started the call (``metadata.resident_id``); others are counted together."""
    metadata = request.get("metadata") if isinstance(request.get("metadata"), dict) else {}
    resident_id = str(metadata.get("resident_id") or "").strip().lower()
    return resident_id if RESIDENT_ID_RE.fullmatch(resident_id) else "others"


class TokenUsage:
    """The hourly token usage ledger and the reads it serves."""

    def __init__(self, accounts: Any, *, changes: SchedulerChanges) -> None:
        self.accounts = accounts
        self.changes = changes

    def record_token_usage(
        self,
        connection: Any,
        *,
        request: dict[str, Any],
        usage: object,
        occurred_at: str,
    ) -> bool:
        normalized = normalize_token_usage(usage)
        if not normalized:
            return False
        provider, account_id = self.accounts.usage_identity(request)
        if not provider or len(provider) > 120:
            provider = "unknown"
        bucket_hour = _usage_bucket_hour(occurred_at)
        resident_id = _usage_resident_id(request)
        updated_at = execution_timestamp()
        connection.execute(
            '\n            INSERT INTO execution_account_usage_hourly (\n                bucket_hour, provider, account_id, resident_id, input_tokens,\n                cached_input_tokens, output_tokens,\n                reasoning_output_tokens, total_tokens, updated_at\n            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)\n            ON CONFLICT(bucket_hour, provider, account_id, resident_id) DO UPDATE SET\n                input_tokens = (\n                    execution_account_usage_hourly.input_tokens\n                    + excluded.input_tokens\n                ),\n                cached_input_tokens = (\n                    execution_account_usage_hourly.cached_input_tokens\n                    + excluded.cached_input_tokens\n                ),\n                output_tokens = (\n                    execution_account_usage_hourly.output_tokens\n                    + excluded.output_tokens\n                ),\n                reasoning_output_tokens = (\n                    execution_account_usage_hourly.reasoning_output_tokens\n                    + excluded.reasoning_output_tokens\n                ),\n                total_tokens = (\n                    execution_account_usage_hourly.total_tokens\n                    + excluded.total_tokens\n                ),\n                updated_at = excluded.updated_at\n            ',
            (
                instant(bucket_hour),
                provider,
                account_id,
                resident_id,
                normalized.get("input_tokens", 0),
                normalized.get("cached_input_tokens", 0),
                normalized.get("output_tokens", 0),
                normalized.get("reasoning_output_tokens", 0),
                normalized.get("total_tokens", 0),
                updated_at,
            ),
        )
        return True

    def record_token_usage_delta(
        self,
        execution_id: str,
        *,
        worker_id: str,
        claim_token: str,
        event_id: str,
        usage: object,
        occurred_at: str = "",
    ) -> dict[str, Any]:
        clean_event_id = str(event_id or "").strip()
        if not clean_event_id or len(clean_event_id) > 256:
            raise ValueError("token usage event id is invalid")
        normalized = normalize_token_usage(usage)
        if not normalized:
            return {"recorded": False, "duplicate": False}
        observed_at = str(occurred_at or execution_timestamp())
        with self.changes.connect() as connection:
            row = assert_owner(
                connection.execute(
                    'SELECT * FROM executions WHERE execution_id = %s FOR UPDATE',
                    (execution_id,),
                ).fetchone(),
                worker_id=worker_id,
                claim_token=claim_token,
            )
            if row["status"] not in ACTIVE_STATUSES:
                connection.rollback()
                raise RuntimeError(
                    f"cannot record token usage in state {row['status']}"
                )
            inserted = connection.execute(
                '\n                INSERT INTO execution_token_usage_events (\n                    execution_id, event_id, occurred_at, usage_json\n                ) VALUES (%s, %s, %s, %s)\n                ON CONFLICT DO NOTHING\n                ',
                (
                    execution_id,
                    clean_event_id,
                    observed_at,
                    compact_json(normalized),
                ),
            ).rowcount
            if not inserted:
                connection.commit()
                return {"recorded": False, "duplicate": True}
            self.record_token_usage(
                connection,
                request=json_object(row["request_json"]),
                usage=normalized,
                occurred_at=observed_at,
            )
            accounted = merge_normalized_usage(
                json_object(row["usage_accounted_json"]),
                normalized,
            )
            connection.execute(
                '\n                UPDATE executions\n                SET usage_accounted_json = %s, updated_at = %s\n                WHERE execution_id = %s\n                ',
                # The hour may be an earlier one; the execution changed now.
                (compact_json(accounted), execution_timestamp(), execution_id),
            )
            connection.commit()
        return {"recorded": True, "duplicate": False}

    def usage_watermarks(self, keys: list[tuple[str, str, str]]) -> dict[tuple[str, str, str], str]:
        """Read the CAS positions for the specific provider, route and native sessions."""
        if not keys:
            return {}
        with self.changes.connect() as connection:
            rows = connection.execute(
                f'SELECT provider, backend_route_id, backend_session_id, usage_counted_until '
                f'FROM "{_database_schema("agent")}".provider_sessions '
                'JOIN unnest(%s::text[], %s::text[], %s::text[]) '
                'AS wanted(provider, backend_route_id, backend_session_id) '
                'USING(provider, backend_route_id, backend_session_id) WHERE usage_counted_until IS NOT NULL',
                tuple(map(list, zip(*keys))),
            ).fetchall()
        return {(row["provider"], row["backend_route_id"], row["backend_session_id"]):
                iso_time(row["usage_counted_until"]) for row in rows}

    def session_windows(self, keys, *, active_since):
        """Only the execution windows on each changed transcript's exact route."""
        if not keys:
            return {}
        agent = f'"{_database_schema("agent")}"'
        with self.changes.connect() as connection:
            rows = connection.execute(
                f"SELECT s.provider,s.backend_route_id,s.backend_session_id,e.agent_id,e.started_at,e.finished_at "
                f"FROM {agent}.provider_sessions s JOIN {agent}.executions e USING(provider_session_ref) "
                "JOIN unnest(%s::text[],%s::text[],%s::text[]) AS wanted(provider,backend_route_id,backend_session_id) "
                "ON (s.provider,s.backend_route_id,s.backend_session_id)=(wanted.provider,wanted.backend_route_id,wanted.backend_session_id) "
                "WHERE e.provider=s.provider AND (e.finished_at IS NULL OR e.finished_at >= %s) "
                "ORDER BY e.started_at,e.execution_id", (*map(list, zip(*keys)), active_since),
            ).fetchall()
        windows = {}
        for row in rows:
            key = (row["provider"], row["backend_route_id"], row["backend_session_id"])
            session = windows.setdefault(key, {"agent_id": row["agent_id"], "executions": []})
            session["executions"].append((iso_time(row["started_at"]), iso_time(row["finished_at"])))
        return windows

    def latest_runtime_root(self, binding_ids: list[str]) -> str:
        """The runtime directory the latest kept request of these bindings named ('' when none)."""
        with self.changes.connect() as connection:
            row = connection.execute(
                "SELECT request_json #>> '{runtime_options,runtime_root}' AS runtime_root FROM executions "
                "WHERE request_json #>> '{session,binding_id}' = ANY(%s) ORDER BY created_at DESC LIMIT 1",
                (list(binding_ids),),
            ).fetchone()
        return str(row["runtime_root"] or "") if row else ""

    def earliest_unfinished_executions(self) -> dict[str, str]:
        """Acceptance time of the oldest unfinished execution for each Resident."""
        with self.changes.connect() as connection:
            rows = connection.execute(
                "SELECT request_json #>> '{metadata,resident_id}' AS resident_id, MIN(created_at) AS created_at "
                "FROM executions WHERE status IN ('preparing','queued','claimed','running') GROUP BY 1"
            ).fetchall()
        return {row["resident_id"]: iso_time(row["created_at"]) for row in rows if row["resident_id"]}

    def record_unattributed_token_usage(
        self,
        key: tuple[str, str, str],
        *,
        expected: str,
        watermark: str,
        request: dict[str, Any],
        requests: list[tuple[str, object, str]],
    ) -> int:
        """Count model requests that belong to no Execution in the hourly ledger.

        ``requests`` are ``(event id, usage, occurred at)`` read from a source
        up to ``watermark``.  They count only while ``key`` still holds
        ``expected``, so each is counted once; one an Execution already
        reported is skipped.  No Execution's own usage changes.
        """
        with self.changes.connect() as connection:
            # Moving the watermark first is the compare-and-set: a concurrent
            # counter of the same range waits on this row, then finds it moved.
            advanced = connection.execute(
                f'UPDATE "{_database_schema("agent")}".provider_sessions SET usage_counted_until=%s '
                'WHERE provider=%s AND backend_route_id=%s AND backend_session_id=%s '
                'AND usage_counted_until IS NOT DISTINCT FROM %s::timestamptz '
                'AND (usage_counted_until IS NULL OR usage_counted_until < %s)',
                (watermark, *key, expected or None, watermark),
            ).rowcount
            if not advanced:
                connection.rollback()
                return 0
            reported = {
                str(row["event_id"])
                for row in connection.execute(
                    'SELECT event_id FROM execution_token_usage_events WHERE event_id = ANY(%s)',
                    ([event_id for event_id, _usage, _at in requests],),
                ).fetchall()
            } if requests else set()
            counted = sum(
                self.record_token_usage(connection, request=request, usage=usage, occurred_at=occurred_at)
                for event_id, usage, occurred_at in requests
                if event_id not in reported
            )
            connection.commit()
        return counted

    def token_usage(
        self,
        *,
        start_hour: str,
        end_hour: str,
        provider: str = "codex",
        include_accounts: bool = False,
    ) -> dict[str, Any]:
        """Read one provider, or all providers with provider='*'."""
        start = _usage_bucket_hour(start_hour)
        end = _usage_bucket_hour(end_hour)
        if start >= end:
            raise ValueError("token usage range must be increasing")
        start_at = datetime.fromisoformat(start.replace("Z", "+00:00"))
        end_at = datetime.fromisoformat(end.replace("Z", "+00:00"))
        if (end_at - start_at).days > 62:
            raise ValueError("token usage range cannot exceed 62 days")
        clean_provider = str(provider or "").strip().lower()
        if not clean_provider or len(clean_provider) > 120:
            raise ValueError("token usage provider is invalid")
        identities = self.accounts.usage_identities()
        clean_provider, requested_account = identities.normalize(clean_provider)
        provider_filter = "" if clean_provider == "*" else " AND provider = ANY(%s)"
        provider_ids = identities.source_providers(clean_provider)
        parameters = (start, end) if clean_provider == "*" else (start, end, provider_ids)
        # Keep account identity until Backend normalization, including aggregate reads.
        dimensions = "bucket_hour, provider, resident_id, account_id"
        totals = ", ".join(f"SUM({key}) AS {key}" for key in TOKEN_USAGE_KEYS)
        with self.changes.connect() as connection:
            rows = connection.execute(
                f"""SELECT {dimensions}, {totals}, MAX(updated_at) AS updated_at
                  FROM execution_account_usage_hourly
                  WHERE bucket_hour >= %s AND bucket_hour < %s{provider_filter}
                  GROUP BY {dimensions} ORDER BY {dimensions}""",
                parameters,
            ).fetchall()
        normalized_rows = {}
        for row in rows:
            item = decode_times(row, ("bucket_hour", "updated_at"))
            item["provider"], item["account_id"] = identities.normalize(item["provider"], item["account_id"])
            if clean_provider != "*" and item["provider"] != clean_provider:
                continue
            if requested_account and item["account_id"] != requested_account:
                continue
            dimensions = ("bucket_hour", "provider", "resident_id") + (("account_id",) if include_accounts else ())
            identity = tuple(item[key] for key in dimensions)
            if identity in normalized_rows:
                previous = normalized_rows[identity]
                for key in TOKEN_USAGE_KEYS:
                    previous[key] += item[key]
                previous["updated_at"] = max(previous["updated_at"], item["updated_at"])
            else:
                normalized_rows[identity] = item
        rows = [normalized_rows[key] for key in sorted(normalized_rows)]
        return {
            "schema": TOKEN_USAGE_SCHEMA,
            "provider": clean_provider,
            "start_hour": start,
            "end_hour": end,
            "rows": [
                {
                    "bucket_hour": row["bucket_hour"],
                    **({"provider": str(row["provider"])} if clean_provider == "*" else {}),
                    "resident_id": str(row["resident_id"]),
                    **({"account_id": str(row["account_id"])} if include_accounts else {}),
                    "usage": {
                        key: int(row[key])
                        for key in TOKEN_USAGE_KEYS
                        if int(row[key]) > 0
                    },
                }
                for row in rows
            ],
            "updated_at": max(
                (row["updated_at"] for row in rows),
                default="",
            ),
        }
