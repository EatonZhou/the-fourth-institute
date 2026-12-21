"""Execution records kept by each owning service.

A record exists for every executed state-changing instruction.  Records with
a Lineage target are grouped under that Lineage; the others under the caller.
Finished records remain available for at least seven days. Active recovery
dependencies are retained until acknowledged. A record keeps what recovery needs: request key, caller,
entry kind, content fingerprint, status, business object references and the
failure — never full responses, Lineage snapshots or message bodies.
"""
from __future__ import annotations

from management_common.canonical_json import canonical_json_digest
import hashlib
import time
from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
from typing import Any, Mapping
from management_common.database.time import iso_time
from management_common.json_columns import json_text
from management_common.location_records import located_record

from .contracts import InstructionCall, InstructionError
from .receipt_schema import PROJECTION_PENDING_CODE, TABLE, create_schema


RETENTION_DAYS = 7
PRUNE_BATCH_SIZE = 128
PRUNE_MAX_BATCHES = 8
# A finished record still held by an Effect that never acknowledged it is freed
# after this long. Digest-only fences last one recovery window after expiry.
RECOVERY_HOLD_DAYS = 30
LONG_LIVED_SWEEP_SECONDS = 3600
# Scalar fields kept as object references.
_REFERENCE_SCALARS = frozenset({
    "status", "state", "phase", "created", "changed", "deleted", "matched", "replayed",
    "ready", "visible", "allowed", "cleanup_pending",
    # A pending projection names what its replay must rebuild.
    "projection",
    "reason",
    # A retried upload still needs its data channel to finish writing bytes.
    "upload_url", "expires_at",
})


def _request_identity(caller: str, instruction: str, key: str) -> str:
    return "\x1f".join((caller, instruction, key))


def _request_digest(identity: str) -> str:
    return hashlib.sha256(identity.encode()).hexdigest()


def references(value: Any, depth: int = 0) -> Any:
    """Reduce a result to business object references (IDs, versions, flags)."""

    if depth > 4:
        return None
    if isinstance(value, Mapping):
        kept: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if isinstance(item, (str, int, float)) and not isinstance(item, bool):
                if (
                    name == "id"
                    or name.endswith("_id")
                    or name.endswith("_version")
                    or name in {"version", "revision", "generation", "cursor"}
                    or name in _REFERENCE_SCALARS
                ) and (not isinstance(item, str) or len(item) <= 240):
                    kept[name] = item
            elif isinstance(item, bool):
                kept[name] = item
            elif isinstance(item, list) and (name.endswith("_ids") or name == "ids"):
                kept[name] = [entry for entry in item if isinstance(entry, str)][:256]
            elif isinstance(item, Mapping):
                nested = references(item, depth + 1)
                if nested:
                    kept[name] = nested
        return kept
    return None


def fingerprint(call: InstructionCall, declaration: Any = None) -> str:
    if declaration is None:
        from .catalog import declaration as lookup
        declaration = lookup(call.instruction)
    parameters = declaration.parameter_map
    arguments = {
        name: value for name, value in call.arguments.items()
        if value is not None or name not in parameters or parameters[name].required or parameters[name].type == "any"
    }
    body = {
        "instruction": call.instruction,
        "arguments": arguments,
        "expected_version": call.expected_version,
    }
    return canonical_json_digest(body, compact=False, default=str)


def _record(row: Any) -> dict[str, Any]:
    return {
        "instruction_id": row["instruction_id"],
        "instruction": row["instruction"],
        "scope_kind": row["scope_kind"],
        "scope_id": row["scope_id"],
        "caller": row["caller"],
        "entry": row["entry"],
        "status": row["status"],
        "created_at": iso_time(row["created_at"]),
        "updated_at": iso_time(row["updated_at"]),
        "references": located_record(row["references_json"]),
        "error": located_record(row["error_json"]),
    }


class ExecutionStore:
    """PostgreSQL execution records for one owning service."""

    def __init__(self, database: Any) -> None:
        self.database = database
        self._next_long_lived = 0.0
        self._interrupted_cursor = ""

    def install(self) -> None:
        """Install this owner's declarations before accepting instructions."""
        with self.database.install_schema() as connection:
            create_schema(connection)

    @contextmanager
    def active_execution(self, instruction_id: str):
        """Protect a live call/recovery across processes, without a transaction.

        Only this instruction's advisory lock spans external work. Domain rows
        and the execution receipt continue to use independent short commits.
        """
        # This dedicated session is never exposed to the business handler.
        # A handler exception does not damage it: let the lock context send an
        # acknowledged unlock before propagating the exception. Closing the
        # session alone leaves a race with PostgreSQL's asynchronous teardown.
        failure = None
        with self.database.advisory_lock(self._activity_key(instruction_id), blocking=False) as acquired:
            try:
                yield acquired
            except BaseException as exc:
                failure = exc
        if failure is not None:
            raise failure

    def _activity_key(self, instruction_id: str) -> int:
        identity = f"{self.database.schema}:hatg-active:{instruction_id}"
        return int.from_bytes(hashlib.sha256(identity.encode()).digest()[:8], "big", signed=True)

    def _settle_interrupted(self, connection: Any, instruction_ids: list[str], now: str, *, returning: bool = False):
        """Callers already hold FOR UPDATE on every candidate. Check each activity lock in the same batch."""
        interrupted = {
            "code": "instruction.failed",
            "message": "执行已中断，业务结果未获确认；请先读取目标对象并核对结果。原幂等键不会重新执行业务操作",
            "retryable": False, "commit_state": "unknown",
            "details": {"reason": "interrupted", "requires_resolution": True},
        }
        keys = [self._activity_key(instruction_id) for instruction_id in instruction_ids]
        statement = (
            f"UPDATE {TABLE} AS receipt SET status='failed', updated_at=%s, "
            "error_json=jsonb_set(%s::jsonb, '{details,instruction_id}', to_jsonb(candidate.id)) "
            "FROM unnest(%s::text[], %s::bigint[]) AS candidate(id, activity_key) "
            "WHERE receipt.instruction_id=candidate.id AND receipt.status='executing' "
            "AND pg_try_advisory_xact_lock(candidate.activity_key)"
        )
        return connection.execute(
            statement + (" RETURNING receipt.*" if returning else ""),
            (now, json_text(interrupted, ensure_ascii=False), instruction_ids, keys),
        )

    def settle_execution(self, instruction_id: str, *, now: str) -> bool:
        """Settle one observed receipt only when its owner is no longer active."""
        def settle(connection: Any) -> bool:
            row = connection.execute(
                f"SELECT instruction_id FROM {TABLE} WHERE instruction_id=%s "
                "AND status='executing' FOR UPDATE SKIP LOCKED", (instruction_id,),
            ).fetchone()
            return bool(row) and bool(self._settle_interrupted(connection, [instruction_id], now).rowcount)

        return self.database.write(settle)

    def settle_interrupted(self, *, now: str) -> int:
        def settle(connection: Any) -> int:
            rows = connection.execute(
                f"SELECT instruction_id FROM {TABLE} WHERE status='executing' "
                "AND instruction_id > %s "
                "ORDER BY instruction_id LIMIT %s FOR UPDATE SKIP LOCKED",
                (self._interrupted_cursor, PRUNE_BATCH_SIZE),
            ).fetchall()
            self._interrupted_cursor = rows[-1][0] if len(rows) == PRUNE_BATCH_SIZE else ""
            return self._settle_interrupted(connection, [row[0] for row in rows], now).rowcount if rows else 0

        return self.database.write(settle)

    def pending_projections(self, *, after: str = "") -> list[dict[str, Any]]:
        with self.database.read() as connection:
            rows = connection.execute(
                f"SELECT * FROM {TABLE} WHERE instruction_id > %s "
                f"AND (error_json ->> 'code') = '{PROJECTION_PENDING_CODE}' "
                "ORDER BY instruction_id LIMIT %s", (after, PRUNE_BATCH_SIZE),
            ).fetchall()
        return [_record(row) for row in rows]

    def begin(
        self,
        *,
        instruction_id: str,
        call: InstructionCall,
        declaration: Any = None,
        caller: str,
        entry: str,
        scope: tuple[str, str],
        now: str,
        recovery_key: str = "",
    ) -> tuple[dict[str, Any], bool]:
        """Register an execution; return (record, replayed)."""

        request_key = call.idempotency_key
        print_ = fingerprint(call, declaration)
        # Each owner runs InstructionMaintenance. A reservation must not also
        # sweep unrelated receipts while holding the owner's execution scope.

        def reserve(connection: Any) -> tuple[dict[str, Any], bool]:
            if request_key:
                identity = _request_identity(caller, call.instruction, request_key)
                connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || "
                    "':hatg-instruction:' || %s, 0))",
                    (identity,),
                )
                existing = connection.execute(
                    f"SELECT *, updated_at < %s::timestamptz - interval '168 hours' AS reusable FROM {TABLE} "
                    "WHERE (caller,instruction,request_key) IN "
                    "((%s,%s,%s),('','',%s)) AND request_key<>'' ORDER BY (status='expired') DESC LIMIT 1 FOR UPDATE",
                    (now, caller, call.instruction, request_key, _request_digest(identity)),
                ).fetchone()
                if existing is None and call.instruction == "DeliverMessage" and entry == "lineage" and recovery_key.startswith("route:"):
                    # Imported acknowledgements have no original arguments or caller. The
                    # trusted route identifies the original occurrence and has just been authorized.
                    imported = connection.execute(
                        f"SELECT * FROM {TABLE} WHERE recovery_key=%s AND request_key=%s AND instruction='DeliverMessage' "
                        "AND status='committed' AND recovery_key<>'' ORDER BY (entry='migration') LIMIT 1 FOR SHARE",
                        (recovery_key, request_key),
                    ).fetchone()
                    if imported:
                        if imported["entry"] != "migration" and imported["fingerprint"] != print_:
                            raise InstructionError("instruction.idempotency_conflict", "Route 已接收不同内容的输入")
                        replay = _record(imported)
                        replay["references"] = {"message_id": (replay["references"] or {})["message_id"],
                                                "resident_id": call.arguments["resident_id"]}
                        return replay, True
                if existing is not None and existing["status"] == "expired" and existing["reusable"]:
                    connection.execute(f"DELETE FROM {TABLE} WHERE instruction_id=%s", (existing["instruction_id"],))
                    # A stale fence can coexist with a later ordinary receipt.
                    # Observe that receipt before admitting a fresh execution.
                    existing = connection.execute(
                        f"SELECT * FROM {TABLE} WHERE caller=%s AND instruction=%s AND request_key=%s FOR UPDATE",
                        (caller, call.instruction, request_key),
                    ).fetchone()
                if existing is not None:
                    if existing["status"] == "expired":
                        raise InstructionError(
                            "instruction.conflict",
                            "这次请求的执行记录已超出恢复窗口；请先核对业务结果，确认后使用新的幂等键提交",
                            details={"reason": "idempotency_window_expired", "retention_days": RETENTION_DAYS},
                            commit_state="unknown",
                        )
                    if existing["fingerprint"] != print_:
                        raise InstructionError(
                            "instruction.idempotency_conflict",
                            "同一幂等键已经用于内容不同的调用",
                            details={"instruction_id": existing["instruction_id"]},
                        )
                    if recovery_key:
                        previous = str(existing["recovery_key"] or "")
                        if previous and previous != recovery_key:
                            raise InstructionError("instruction.conflict", "同一请求仍被另一次 Effect 激活依赖")
                        if previous != recovery_key:
                            connection.execute(f"UPDATE {TABLE} SET recovery_key=%s WHERE instruction_id=%s",
                                               (recovery_key, existing["instruction_id"]))
                    if existing["status"] == "executing":
                        settled = self._settle_interrupted(
                            connection, [existing["instruction_id"]], now, returning=True,
                        ).fetchone()
                        if settled is None:
                            raise InstructionError(
                                "instruction.in_progress",
                                "使用同一幂等键的请求仍在执行",
                                details={"instruction_id": existing["instruction_id"]},
                                retryable=True,
                                commit_state="unknown",
                            )
                        existing = settled
                    return _record(existing), True
            targets = {}
            if call.instruction == "DeliverMessage":
                message = call.arguments.get("message") or {}
                if isinstance(message, Mapping):
                    mid = message.get("message_id")
                    if not mid and request_key:
                        from management_common.message_identity import derived_message_identity
                        mid = derived_message_identity("isa-deliver", call.arguments["resident_id"], caller, request_key)
                    targets = {"resident_id": call.arguments["resident_id"], "message_id": mid}
            connection.execute(
                f"INSERT INTO {TABLE}(instruction_id, instruction, scope_kind, scope_id, caller, entry, "
                "request_key, fingerprint, status, created_at, updated_at, references_json, error_json, recovery_key) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'executing',%s,%s,%s,'null',%s)",
                (instruction_id, call.instruction, scope[0], scope[1], caller, entry,
                 request_key, print_, now, now, json_text({"recovery_target": targets} if targets else None), recovery_key),
            )
            return {"instruction_id": instruction_id, "status": "executing"}, False

        return self.database.write(reserve)

    def prune(self, *, now: str) -> int:
        """Bounded maintenance, independent of request reservation transactions.

        Taking the same request lock as begin prevents expiry racing a retry.
        Never count a scope's entire history on the instruction hot path.
        """
        cutoff = (datetime.fromisoformat(now.replace("Z", "+00:00")) - timedelta(days=RETENTION_DAYS))
        cutoff_text = cutoff.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        eligible = ("updated_at < %s AND updated_at::timestamptz < %s::timestamptz "
                    "AND status IN ('committed','failed') AND recovery_key='' "
                    "AND error_json->>'commit_state' IS DISTINCT FROM 'unknown' "
                    "AND NOT (scope_kind='installation' AND entry='installer' AND caller='offline-installation' "
                    "AND instruction='InitializeReleaseFeature') "
                    "AND coalesce(error_json ->> 'code','') <> 'instruction.projection_pending'")

        def remove(connection: Any) -> tuple[int, int]:
            rows = connection.execute(
                f"SELECT instruction_id,caller,instruction,request_key FROM {TABLE} WHERE {eligible} "
                "ORDER BY updated_at,instruction_id LIMIT %s", (cutoff_text, cutoff_text, PRUNE_BATCH_SIZE),
            ).fetchall()
            count = 0
            identities = {
                row["instruction_id"]: _request_identity(row["caller"], row["instruction"], row["request_key"])
                for row in rows if row["request_key"]
            }
            if identities:
                # Try each request lock just as in begin. Keep the update in the
                # next statement so it rechecks eligibility after taking the locks.
                locked = connection.execute(
                    "SELECT id FROM unnest(%s::text[], %s::text[]) AS requests(id, identity) "
                    "WHERE pg_try_advisory_xact_lock(hashtextextended(current_schema() || "
                    "':hatg-instruction:' || requests.identity, 0))",
                    (list(identities), list(identities.values())),
                ).fetchall()
                if locked:
                    ready = [row[0] for row in locked]
                    digests = [_request_digest(identities[ident]) for ident in ready]
                    count += connection.execute(
                        f"UPDATE {TABLE} SET status='expired', updated_at=%s, request_key=fence.digest, "
                        "scope_kind='',scope_id='',caller='',instruction='',entry='',fingerprint='', "
                        "references_json='null',error_json='null' "
                        "FROM unnest(%s::text[], %s::text[]) AS fence(id, digest) "
                        f"WHERE instruction_id=fence.id AND request_key<>'' AND {eligible}",
                        (now, ready, digests, cutoff_text, cutoff_text),
                    ).rowcount
            unkeyed = [row["instruction_id"] for row in rows if not row["request_key"]]
            if unkeyed:
                count += connection.execute(
                    f"DELETE FROM {TABLE} WHERE instruction_id=ANY(%s) AND request_key='' AND {eligible}",
                    (unkeyed, cutoff_text, cutoff_text),
                ).rowcount
            return count, len(rows)

        # A full batch means more may be waiting: continue for a bounded number
        # of batches so sustained writes cannot outrun the sweep.
        total = 0
        for _ in range(PRUNE_MAX_BATCHES):
            removed, fetched = self.database.write(remove)
            total += removed
            if fetched < PRUNE_BATCH_SIZE or not removed:
                break
        self._prune_long_lived(now=now)
        return total

    def _prune_long_lived(self, *, now: str) -> None:
        """Hourly: free recovery holds nobody acknowledged and expire old replay fences."""
        if time.monotonic() < self._next_long_lived:
            return
        self._next_long_lived = time.monotonic() + LONG_LIVED_SWEEP_SECONDS
        moment = datetime.fromisoformat(now.replace("Z", "+00:00")).astimezone(timezone.utc)
        hold_cutoff = (moment - timedelta(days=RECOVERY_HOLD_DAYS)).isoformat()
        guard_cutoff = (moment - timedelta(days=RETENTION_DAYS)).isoformat()

        def sweep(connection: Any) -> int:
            # A finished record whose Effect never acknowledged it (the activation
            # died) must not stay forever; the ordinary sweep then expires it.
            connection.execute(
                f"UPDATE {TABLE} SET recovery_key='' WHERE recovery_key<>'' AND recovery_key NOT LIKE 'route:%%' "
                "AND status IN ('committed','failed') AND updated_at < %s::timestamptz "
                "AND error_json->>'commit_state' IS DISTINCT FROM 'unknown' "
                    "AND coalesce(error_json ->> 'code','') <> 'instruction.projection_pending'",
                (hold_cutoff,),
            )
            return connection.execute(
                f"DELETE FROM {TABLE} WHERE instruction_id IN ("
                f"SELECT instruction_id FROM {TABLE} WHERE status='expired' AND updated_at < %s::timestamptz "
                "ORDER BY updated_at LIMIT %s FOR UPDATE SKIP LOCKED)",
                (guard_cutoff, PRUNE_BATCH_SIZE * PRUNE_MAX_BATCHES),
            ).rowcount

        if self.database.write(sweep) == PRUNE_BATCH_SIZE * PRUNE_MAX_BATCHES:
            # Drain an existing backlog in bounded passes at the maintenance cadence.
            self._next_long_lived = time.monotonic() + 60

    def discard(self, instruction_id: str) -> None:
        """Release an unfinished reservation whose failure committed nothing and may be retried."""
        self.database.write(lambda connection: connection.execute(
            f"DELETE FROM {TABLE} WHERE instruction_id=%s AND status='executing'", (instruction_id,),
        ))

    def release_recovery(self, *, caller: str, recovery_key: str, instruction_ids: list[str]) -> int:
        if not recovery_key or not instruction_ids:
            return 0
        return self.database.write(lambda connection: connection.execute(
            f"UPDATE {TABLE} SET recovery_key='' WHERE caller=%s AND recovery_key=%s AND instruction_id=ANY(%s)",
            (caller, recovery_key, instruction_ids),
        ).rowcount)

    def save_owner_result(self, instruction_id, result, *, connection=None, declaration=None):
        # The domain supplies only final IDs and flags. A witness written on
        # its connection rolls back with the business fact it describes.
        from psycopg import sql
        refs = references(result)
        if declaration and isinstance(refs, dict):
            refs.update({key: result[key] for key in declaration.replay_fields if key in result})
        def save(conn):
            conn.execute(
                sql.SQL("UPDATE {} SET references_json=%s WHERE instruction_id=%s AND status='executing'").format(
                    sql.Identifier(self.database.schema, TABLE)),
                (json_text({"owner_result": refs}), instruction_id),
            )
        if connection is None:
            self.database.write(save)
        else:
            save(connection)

    def reconcile_owner_result(self, instruction_id):
        """Atomic promotion, including concurrent same-key and receipt reads."""
        row = self.database.write(lambda conn: conn.execute(
            f"UPDATE {TABLE} SET status='committed', error_json='null', "
            "references_json=references_json->'owner_result', updated_at=now() WHERE instruction_id=%s "
            "AND status='failed' AND error_json->>'commit_state'='unknown' AND references_json ? 'owner_result' "
            "RETURNING *",
            (instruction_id,),
        ).fetchone())
        # A concurrent observer may already have promoted the receipt.
        return _record(row) if row is not None else self.get(instruction_id)

    def finish(
        self,
        instruction_id: str,
        *,
        status: str,
        now: str,
        result: Any = None,
        error: Mapping[str, Any] | None = None,
        declaration: Any = None,
        return_record: bool = False,
    ) -> dict[str, Any] | None:
        if getattr(declaration, "name", None) == "UpdateSharedState" and isinstance(result, Mapping):
            refs = {field: result[field] for field in ("matched", "changed", "expires_at") if field in result}
        else:
            refs = references(result)
        if declaration is not None and isinstance(result, Mapping) and isinstance(refs, dict):
            # The fields the declaration marks for replay are kept as reported.
            refs.update({name: result[name] for name in declaration.replay_fields if name in result})
        stored_error = None
        if error:
            stored_error = {
                key: error[key]
                for key in ("code", "message", "retryable", "commit_state")
                if key in error
            }
            stored_error["message"] = str(stored_error.get("message") or "")[:1000]
            details = error.get("details") if isinstance(error.get("details"), Mapping) else {}
            stored_error["details"] = references(details) or {}
            # This fixed protocol token authorizes projection-only replay of a
            # committed instruction. Dropping it changes retryable=true into
            # false when the persisted error is serialized on replay.
            if details.get("retry") == "same_instruction_same_idempotency_key":
                stored_error["details"]["retry"] = details["retry"]
            if isinstance(details.get("projection_failures"), list):
                stored_error["details"]["projection_failures"] = [
                    references(item) for item in details["projection_failures"]
                ]
        # Only recovery consumers need the persisted, redacted form back.
        statement = (
            f"UPDATE {TABLE} SET status=%s, updated_at=%s, references_json=CASE "
            "WHEN %s AND references_json ?| ARRAY['owner_result','recovery_target'] THEN references_json ELSE %s::jsonb END, error_json=%s "
            "WHERE instruction_id=%s AND status<>'expired'"
        )
        parameters = (
            status, now, bool(error and error.get("commit_state") == "unknown"),
            json_text(refs, ensure_ascii=False, separators=(",", ":")),
            json_text(stored_error, ensure_ascii=False, separators=(",", ":")),
            instruction_id,
        )

        def update(connection):
            if return_record:
                return connection.execute(statement + " RETURNING *", parameters).fetchone()
            connection.execute(statement, parameters)

        row = self.database.write(update)
        return _record(row) if row is not None else None

    def committed_projection_for_retry(
        self, caller: str, call: InstructionCall, declaration: Any, recovery_key: str,
    ) -> dict[str, Any] | None:
        """Read an exact pending receipt without reserving a key or recording a call."""
        with self.database.read() as connection:
            row = connection.execute(
                f"SELECT * FROM {TABLE} WHERE caller=%s AND instruction=%s AND request_key=%s "
                "AND fingerprint=%s AND status='committed' "
                "AND error_json->>'code'=%s AND error_json->>'commit_state'='committed' "
                "AND (%s='' OR recovery_key=%s)",
                (caller, call.instruction, call.idempotency_key, fingerprint(call, declaration),
                 PROJECTION_PENDING_CODE, recovery_key, recovery_key),
            ).fetchone()
        return _record(row) if row is not None else None

    def record_query_failure(self, invocation, scope, error, now):
        """Expose an uncertain read by execution ID without caching ordinary query responses."""
        failure = error.to_dict()
        failure["message"] = failure["message"][:1000]
        failure["details"] = references(failure.get("details")) or {}
        self.database.write(lambda connection: connection.execute(
            f"INSERT INTO {TABLE}(instruction_id,instruction,scope_kind,scope_id,caller,entry,"
            "request_key,fingerprint,status,created_at,updated_at,references_json,error_json,recovery_key) "
            "VALUES (%s,%s,%s,%s,%s,%s,'',%s,'failed',%s,%s,'null',%s,'') "
            "ON CONFLICT (instruction_id) DO NOTHING",
            (invocation.instruction_id, invocation.name, *scope, invocation.caller, invocation.entry,
             fingerprint(invocation.call, invocation.declaration), now, now, json_text(failure)),
        ))

    def _request_row(self, caller: str, instruction: str, request_key: str, *, id_only: bool):
        if not request_key:
            return None
        columns = "instruction_id" if id_only else "*"
        with self.database.read() as connection:
            return connection.execute(
                f"SELECT {columns} FROM {TABLE} WHERE caller=%s AND instruction=%s AND request_key=%s AND status<>'expired'",
                (caller, instruction, request_key),
            ).fetchone()

    def find_instruction_id(self, *, caller: str, instruction: str, request_key: str) -> str:
        """Read only the original caller/instruction/key index; never reserve or replay."""
        row = self._request_row(caller, instruction, request_key, id_only=True)
        return str(row["instruction_id"]) if row is not None else ""

    def get_for_request(self, *, caller: str, instruction: str, request_key: str) -> dict[str, Any] | None:
        row = self._request_row(caller, instruction, request_key, id_only=False)
        return _record(row) if row is not None else None

    def get(self, instruction_id: str) -> dict[str, Any] | None:
        with self.database.read() as connection:
            row = connection.execute(
                f"SELECT * FROM {TABLE} WHERE instruction_id=%s AND status<>'expired'", (instruction_id,),
            ).fetchone()
        return _record(row) if row is not None else None
