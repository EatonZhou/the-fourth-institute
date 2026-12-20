from __future__ import annotations
from management_common.clock import utc_now

import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from management_common.clock import utc_now_iso_auto as now_iso
from management_common.directory.retention import enqueue_directory_cleanup
from management_portal.execution.activity_redaction import redact_sensitive_text
from management_common.process.observation import process_identity, process_is_alive
from psycopg.types.json import Jsonb
from .storage import deployment, store
from management_portal.features.test_framework.run_ids import new_test_run_id
from management_portal.features.test_framework.tau_usage_report import report_counts


LOGGER = logging.getLogger(__name__)


TERMINAL = frozenset({"reported", "passed", "failed", "cancelled", "error", "unsupported"})
# Why a result did not pass.  The framework sets what it can tell from the run
# (a precondition that kept the case from running, a runner or process that
# broke); a failed verdict stays ``unknown`` until someone looks at it.
FAILURE_CLASSES = ("product", "test", "environment", "precondition", "concurrent-change", "unknown")


def failure_class(status: str, returncode: int | None, details: dict[str, Any]) -> str:
    """The failure class of one result ('' when it passed or was cancelled)."""

    if status in {"reported", "passed", "cancelled"}:
        return ""
    declared = str(details.get("failure_class") or "")
    if declared in FAILURE_CLASSES:
        return declared
    if status == "unsupported":
        return "precondition"
    if status == "error" or (returncode is not None and returncode < 0):
        return "environment"
    return "unknown"


def aggregate_status(statuses: list[str]) -> str:
    """The most severe status: error, unsupported, failed, cancelled, then passed."""
    for candidate in ("error", "unsupported", "failed", "cancelled"):
        if candidate in statuses:
            return candidate
    return "reported" if "reported" in statuses else "passed"


def is_tau_run(record: dict[str, Any]) -> bool:
    plan = record.get("plan") if isinstance(record.get("plan"), dict) else {}
    return plan.get("campaign") == "tau" or any(
        selected.get("runner", {}).get("id") == "tau" for selected in plan.get("selected", [])
    )


OUTPUT_LIMIT = 180_000
GROUP_OUTPUT_LIMIT = 60_000


def _redact_run_data(value: Any, *, _depth: int = 0) -> Any:
    """Redact free-form runner output without interpreting catalog field names."""
    if _depth >= 30:
        return "[REDACTED]"
    if isinstance(value, dict):
        return {
            key: _redact_run_data(item, _depth=_depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_run_data(item, _depth=_depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_run_data(item, _depth=_depth + 1) for item in value)
    if isinstance(value, str):
        return redact_sensitive_text(value.replace("\0", "\ufffd"))
    return value


def _executor_alive(record: dict[str, Any]) -> bool:
    owner = record.get("executor")
    if isinstance(owner, dict):
        return process_is_alive(owner)
    # Records from before executor identities were introduced keep their PID
    # until they finish or are recovered; new claims always store an identity.
    try:
        value = int(record.get("executor_pid"))
        if value <= 0:
            return False
        os.kill(value, 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def _team_cleanup_active(record: dict[str, Any]) -> bool:
    for group in record.get("groups") or []:
        recovery = group.get("cleanup_recovery") or {}
        if recovery.get("status") == "running" and _executor_alive(recovery):
            return True
    return False


class RunRecords:
    """Owns durable Run Result records; it does not know runner commands."""

    def __init__(self, state_root: Path):
        self.state_root = state_root
        self.deployment = deployment(state_root)
        self.db = store()

    @staticmethod
    def _run_id(value: object) -> str:
        run_id = str(value or "").strip()
        if not re.fullmatch(r"testrun_[0-9a-f]{16}", run_id):
            raise ValueError("测试运行 ID 无效")
        return run_id

    def _record(self, connection, run_id, *, lock=False):
        row = connection.execute(
            "SELECT record FROM runs WHERE deployment=%s AND run_id=%s" + (" FOR UPDATE" if lock else ""),
            (self.deployment, run_id),
        ).fetchone()
        if row is None:
            raise KeyError(f"未知测试运行：{run_id}")
        return row[0]

    @staticmethod
    def _index_entry(record: dict[str, Any]) -> dict[str, Any]:
        plan = record.get("plan") if isinstance(record.get("plan"), dict) else {}
        selected = []
        for item in plan.get("selected") or []:
            if not isinstance(item, dict):
                continue
            runner = item.get("runner") if isinstance(item.get("runner"), dict) else {}
            selected.append({
                "case_id": str(item.get("case_id") or ""),
                "runner": {"id": str(runner.get("id") or "")},
            })
        return {
            "run_id": str(record.get("run_id") or ""),
            "status": str(record.get("status") or ""),
            "created_by": str(record.get("created_by") or ""),
            "created_at": str(record.get("created_at") or ""),
            "started_at": str(record.get("started_at") or ""),
            "finished_at": str(record.get("finished_at") or ""),
            **({"usage_summary": report_counts(record.get("results") or [])} if is_tau_run(record) else {}),
            "plan": {
                "campaign": str(plan.get("campaign") or ""),
                "selected": selected,
            },
        }

    def _write(self, connection, record, *, create=False):
        # The small history projection shares both row and commit with detail.
        clean = _redact_run_data(record)
        params = (Jsonb(clean), Jsonb(self._index_entry(clean)), self.deployment, self._run_id(clean["run_id"]))
        if create:
            connection.execute("INSERT INTO runs (record, summary, deployment, run_id) VALUES (%s,%s,%s,%s)", params)
        elif not connection.execute(
            "UPDATE runs SET record=%s, summary=%s WHERE deployment=%s AND run_id=%s", params
        ).rowcount:
            raise KeyError(f"未知测试运行：{clean['run_id']}")

    def _mutate(self, run_id: str, mutation) -> dict[str, Any]:
        with self.db.transaction() as connection:
            record = self._record(connection, run_id, lock=True)
            mutation(record)
            if record.get("run_id") != run_id:
                raise ValueError("不能更换测试运行 ID")
            record["updated_at"] = now_iso()
            self._write(connection, record)
            return record

    def create(self, plan: dict[str, Any], actor: str) -> dict[str, Any]:
        run_id = new_test_run_id()
        stamp = now_iso()
        group_specs = plan.get("execution", {}).get("groups") or []
        record = {
            "run_id": run_id,
            "plan": plan,
            "status": "queued",
            "created_by": actor,
            "executor": process_identity(),
            "created_at": stamp,
            "updated_at": stamp,
            "started_at": "",
            "finished_at": "",
            "current_case_id": "",
            "active_case_ids": [],
            "output": "",
            "results": [],
            "error": "",
            "groups": [
                {
                    "group_id": str(group.get("group_id") or ""),
                    "module_id": str(group.get("module_id") or ""),
                    "label": str(group.get("label") or ""),
                    "lane": str(group.get("lane") or ""),
                    "runner": str(group.get("runner") or "").strip(),
                    "status": "queued",
                    "current_case_id": "",
                    "output": "",
                    "results": [],
                    "error": "",
                    "active_invocation": {},
                }
                for group in group_specs
            ],
            "report": {},
        }
        with self.db.transaction() as connection:
            self._write(connection, record, create=True)
        return dict(record)

    def run_ids(self) -> set[str]:
        with self.db.read() as connection:
            return {row[0] for row in connection.execute(
                "SELECT run_id FROM runs WHERE deployment=%s", (self.deployment,)
            )}

    def _active(self, connection, run_ids=None, *, lock=False):
        query = "SELECT record FROM runs WHERE deployment=%s AND summary->>'status' <> ALL(%s)"
        params = [self.deployment, list(TERMINAL)]
        if run_ids is not None:
            query += " AND run_id = ANY(%s)"
            params.append(list(run_ids))
        query += " ORDER BY ordinal"
        if lock:
            query += " FOR UPDATE"
        return (row[0] for row in connection.execute(query, params))

    def invocation_holders(self) -> dict[tuple[str, str], str]:
        """Persisted TAU invocations reserve their module across executor restarts."""
        with self.db.read() as connection:
            return {(record["run_id"], group["group_id"]): group.get("status", "")
                    for record in self._active(connection)
                    for group in record.get("groups") or [] if group.get("active_invocation")}

    def get(self, run_id: str) -> dict[str, Any]:
        with self.db.read() as connection:
            return self._record(connection, run_id)

    def _delete(self, connection, run_id, run_root, operation):
        if run_root is not None:
            enqueue_directory_cleanup((run_root / self._run_id(run_id)).absolute(), owner_id=run_id,
                                      operation_id=operation + ":" + run_id, actor="directory-retention",
                                      connection=connection)
        connection.execute("DELETE FROM runs WHERE deployment=%s AND run_id=%s", (self.deployment, run_id))

    def delete_many(self, run_ids: list[str], *, run_root: Path | None = None) -> list[dict[str, Any]]:
        """Atomically delete terminal Run Result records."""
        normalized = list(dict.fromkeys(str(run_id or "").strip() for run_id in run_ids))
        if not normalized or any(not run_id for run_id in normalized):
            raise ValueError("请选择要删除的测试运行报告")
        with self.db.transaction() as connection:
            records = {row[0]: row[1] for row in connection.execute(
                "SELECT run_id, record FROM runs WHERE deployment=%s AND run_id = ANY(%s) ORDER BY ordinal FOR UPDATE",
                (self.deployment, normalized),
            )}
            for run_id in normalized:
                if run_id not in records:
                    raise KeyError(f"未知测试运行：{run_id}")
            active = [run_id for run_id in normalized if records[run_id].get("status") not in TERMINAL]
            if active:
                raise ValueError(f"运行尚未结束，不能删除报告：{active[0]}")
            for run_id, record in records.items():
                if _team_cleanup_active(record):
                    raise ValueError(f"TAU 团队清理正在执行，不能删除报告：{run_id}")
            for run_id in records:
                self._delete(connection, run_id, run_root, "report-delete")
            return [records[run_id] for run_id in normalized]

    def update(self, run_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        patch = _redact_run_data(patch)
        record = self._mutate(run_id, lambda item: item.update(patch))
        if patch.get('status') in TERMINAL:
            return self.finish_cleanup(run_id)
        return record

    @staticmethod
    def _cleanup_receipt(run_id):
        from .run_cleanup import finish_run
        try:
            return finish_run(run_id)
        except Exception as error:
            return {'status': 'error', 'errors': [str(error)]}

    @staticmethod
    def _apply_cleanup_receipt(item, receipt):
        previous = item.get('resource_cleanup', {})
        changed = previous != receipt
        # This field is a diagnostic summary, not a log of every maintenance
        # attempt. Retrying the same unresolved error must not grow it forever.
        new_errors = [error for error in receipt.get('errors', [])
                      if error not in previous.get('errors', [])]
        item['resource_cleanup'] = receipt
        if receipt['status'] == 'error':
            changed = changed or item.get('status') != 'error'
            item['status'] = 'error'
            if new_errors:
                item['error'] = '；'.join(filter(None, [item.get('error', ''), *new_errors]))
        return changed

    def finish_cleanup(self, run_id):
        receipt = self._cleanup_receipt(run_id)
        return self._mutate(run_id, lambda item: self._apply_cleanup_receipt(item, receipt))

    def finish_pending_cleanup(self):
        """Run domain cleanup outside transactions. Recheck after concurrent edits or deletion."""
        with self.db.read() as connection:
            pending = [row[0] for row in connection.execute(
                """SELECT run_id FROM runs WHERE deployment=%s AND summary->>'status'=ANY(%s)
                   AND record#>>'{resource_cleanup,status}' IS DISTINCT FROM 'complete' ORDER BY ordinal""",
                (self.deployment, list(TERMINAL)),
            )]
        updated, errors = [], []
        for run_id in pending:
            receipt = self._cleanup_receipt(run_id)
            with self.db.transaction() as connection:
                try:
                    item = self._record(connection, run_id, lock=True)
                except KeyError:
                    continue
                if item.get('status') not in TERMINAL or item.get('resource_cleanup', {}).get('status') == 'complete':
                    continue
                errors.extend(receipt.get('errors', []))
                if self._apply_cleanup_receipt(item, receipt):
                    item['updated_at'] = now_iso()
                    self._write(connection, item)
                    updated.append(run_id)
        return {'updated': updated, 'errors': errors}

    def expire(self, run_root: Path, *, now=None):
        """Expire terminal reports and enqueue evidence deletion in the same commit."""
        cutoff = (now or utc_now()) - timedelta(days=7)
        removed = []
        with self.db.transaction() as connection:
            for row in connection.execute(
                """SELECT record FROM runs WHERE deployment=%s AND summary->>'status'=ANY(%s)
                   AND summary->>'finished_at' <> '' ORDER BY ordinal FOR UPDATE""",
                (self.deployment, list(TERMINAL)),
            ):
                item = row[0]
                if datetime.fromisoformat(item['finished_at'].replace('Z', '+00:00')) > cutoff:
                    continue
                if not _team_cleanup_active(item):
                    self._delete(connection, item['run_id'], run_root, "expire")
                    removed.append(item['run_id'])
        return removed

    def append_output(self, run_id: str, text: str, *, group_id: str = "") -> dict[str, Any]:
        text = redact_sensitive_text(text)
        def append(item):
            item["output"] = (str(item.get("output") or "") + text)[-OUTPUT_LIMIT:]
            if group_id:
                for group in item.get("groups") or []:
                    if group.get("group_id") == group_id:
                        group["output"] = (str(group.get("output") or "") + text)[-GROUP_OUTPUT_LIMIT:]
                        break
        return self._mutate(run_id, append)

    @staticmethod
    def _project_active_cases(item: dict[str, Any]) -> None:
        active = [
            str(group.get("current_case_id") or "")
            for group in item.get("groups") or []
            if group.get("status") == "running" and group.get("current_case_id")
        ]
        item["active_case_ids"] = active
        item["current_case_id"] = active[0] if len(active) == 1 else ""

    def update_group(self, run_id: str, group_id: str, patch: dict[str, Any],
                     *, preserve_delivery_settlement: bool = False) -> dict[str, Any]:
        patch = _redact_run_data(patch)
        def update_group_record(item):
            for group in item.get("groups") or []:
                if group.get("group_id") == group_id:
                    if not (preserve_delivery_settlement and group.get("delivery_settlement")):
                        group.update(patch)
                    break
            else:
                raise KeyError(f"未知测试运行分组：{group_id}")
            self._project_active_cases(item)
        return self._mutate(run_id, update_group_record)

    def apply_progress(
        self,
        run_id: str,
        *,
        output: dict[str, str],
        results: list[tuple[str, dict[str, Any]]],
        groups: dict[str, dict[str, Any]],
        expected_active_invocations: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Write a batch of group output, results and group changes in one record update.

        An executor running many processes reports through this single write
        per interval instead of rewriting the record for every line or result.
        """
        if not output and not results and not groups:
            return self.get(run_id)
        output = {group_id: redact_sensitive_text(text) for group_id, text in output.items() if text}
        results = [(group_id, _redact_run_data(result)) for group_id, result in results]
        groups = {group_id: _redact_run_data(patch) for group_id, patch in groups.items()}

        def apply(item):
            by_id = {str(group.get("group_id") or ""): group for group in item.get("groups") or []}
            for group_id, invocation in (expected_active_invocations or {}).items():
                original = by_id.get(group_id, {})
                if (item.get("status") != "running" or original.get("status") != "running"
                        or original.get("active_invocation") != invocation
                        or original.get("current_case_id") != invocation.get("case_id")):
                    raise ValueError("原 TAU 活动调用已改变，拒绝写入结算")
            for group_id, text in output.items():
                item["output"] = (str(item.get("output") or "") + text)[-OUTPUT_LIMIT:]
                if group_id in by_id:
                    group = by_id[group_id]
                    group["output"] = (str(group.get("output") or "") + text)[-GROUP_OUTPUT_LIMIT:]
            for group_id, result in results:
                item.setdefault("results", []).append(result)
                if group_id in by_id:
                    by_id[group_id].setdefault("results", []).append(result)
            for group_id, patch in groups.items():
                if group_id not in by_id:
                    raise KeyError(f"未知测试运行分组：{group_id}")
                by_id[group_id].update(patch)
            self._project_active_cases(item)
        return self._mutate(run_id, apply)

    def claim(self, run_id: str, identity: dict[str, Any]) -> dict[str, Any] | None:
        """Make the calling executor the owner of a run; None when there is nothing for it to run.

        A queued run starts. A run whose executor is gone is taken over: a TAU
        Campaign continues where it stopped and a cancelling one finishes its
        cancellation; a local run cannot continue and is closed.
        """
        with self.db.transaction() as connection:
            record = self._record(connection, run_id, lock=True)
            stamp = now_iso()
            status = record.get("status")
            if status in TERMINAL:
                return None
            if status == "cancelling" and not record.get("started_at"):
                # Cancelled before any executor started it.
                record.update({"status": "cancelled", "finished_at": stamp})
                for group in record.get("groups") or []:
                    if group.get("status") not in TERMINAL:
                        group["status"] = "cancelled"
            elif status == "queued":
                record.update({"status": "running", "started_at": record.get("started_at") or stamp, "executor": identity})
            elif _executor_alive(record):
                return None
            elif is_tau_run(record):
                record["executor"] = identity
            else:
                self._close_interrupted(record, stamp)
            # Written by framework versions that resumed TAU inside Web.
            record.pop("recovery_pending", None)
            record["updated_at"] = stamp
            self._write(connection, record)
            return dict(record) if record.get("executor") == identity and record["status"] not in TERMINAL else None

    def append_result(self, run_id: str, group_id: str, result: dict[str, Any]) -> dict[str, Any]:
        result = _redact_run_data(result)
        def append(item):
            item.setdefault("results", []).append(result)
            for group in item.get("groups") or []:
                if group.get("group_id") == group_id:
                    group.setdefault("results", []).append(result)
                    break
        return self._mutate(run_id, append)

    def _recent(self, limit, *, summaries):
        column = "summary" if summaries else "record"
        with self.db.read() as connection:
            return [row[0] for row in connection.execute(
                f"SELECT {column} FROM runs WHERE deployment=%s ORDER BY ordinal DESC LIMIT %s",
                (self.deployment, None if limit is None else max(1, min(limit, 100))),
            )]

    def recent(self, limit: int | None = None) -> list[dict[str, Any]]:
        return self._recent(limit, summaries=False)

    def recent_summaries(self, limit: int = 100) -> list[dict[str, Any]]:
        return self._recent(limit, summaries=True)

    @staticmethod
    def _close_interrupted(item: dict[str, Any], stamp: str) -> None:
        """Close a local run whose executor is gone; its processes went with it."""
        item.update({
            "status": "error",
            "error": "测试执行进程在运行完成前退出。",
            "current_case_id": "",
            "active_case_ids": [],
            "finished_at": stamp,
            "updated_at": stamp,
        })
        for group in item.get("groups") or []:
            if group.get("status") not in TERMINAL:
                group.update({
                    "status": "error",
                    "error": "测试执行进程在本组完成前退出。",
                    "current_case_id": "",
                })

    def recover_interrupted(self, run_ids: set[str] | None = None) -> int:
        """Close started local runs (all, or the given ones) whose executor process is gone."""
        return self._scan_recovery(run_ids, close_interrupted=True)[0]

    def recover_unowned(self, run_ids: set[str] | None = None) -> list[str]:
        """Close interrupted local runs and select resumable work in one scan."""
        return self._scan_recovery(run_ids, close_interrupted=True)[1]

    def _scan_recovery(self, run_ids, *, close_interrupted):
        with self.db.transaction() as connection:
            stamp = now_iso()
            recovered, unowned = 0, []
            for item in self._active(connection, run_ids, lock=close_interrupted):
                if _executor_alive(item):
                    continue
                if close_interrupted and item.get('status') != 'queued' and not is_tau_run(item):
                    self._close_interrupted(item, stamp)
                    recovered += 1
                    self._write(connection, item)
                else:
                    unowned.append(item['run_id'])
            return recovered, unowned

    def unowned(self, run_ids: set[str] | None = None) -> list[str]:
        """Unfinished runs (all, or the given ones) that no live executor owns."""
        return self._scan_recovery(run_ids, close_interrupted=False)[1]

    def request_cancel(self, run_id: str) -> dict[str, Any]:
        def cancel(item):
            if item.get("status") not in TERMINAL:
                item["status"] = "cancelling"
        return self._mutate(run_id, cancel)


# A reader retries an executor launch for the same run at most this often.
RELAUNCH_SECONDS = 30.0


class RunCoordinator:
    "Owns the run lifecycle in the Portal process: create, launch, read, cancel, delete.\n\n    Every run executes in its own Test executor unit (``management_portal.features.test_framework.executor``):\n    local runs as sandboxed batches, TAU Campaigns against the real DEV. This\n    process starts the unit through ``launch`` and afterwards only reads and\n    annotates the run's records, so restarting it never stops a run.\n    "

    def __init__(
        self,
        records: RunRecords,
        run_root: Path,
        *,
        launch: Callable[[str], None] | None = None,
    ):
        self.records = records
        self.run_root = run_root
        self.launch = launch or self._launch_unit
        self._lock = threading.Lock()
        self._launched_at: dict[str, float] = {}

    def _launch_unit(self, run_id: str) -> None:
        from .executor_launch import launch_unit

        launch_unit(run_id, self.records.state_root, tau=is_tau_run(self.records.get(run_id)))

    def start(self, plan: dict[str, Any], actor: str) -> dict[str, Any]:
        if not plan.get("executable") or not plan.get("selected"):
            raise ValueError("运行计划没有可执行的测试实现")
        if is_tau_run({"plan": plan}):
            from management_portal.society_service.application_target_configuration import admission_scope

            # The shared admission lock covers durable acceptance. A freeze
            # waits for this record, while already accepted executors may run.
            with admission_scope("tau"):
                record = self.records.create(plan, actor)
        else:
            from management_portal.features.test_framework.catalog import ROOT
            from management_portal.features.test_framework.run_source import committed_source

            commit = committed_source(ROOT)
            record = self.records.create({**plan, "source_commit": commit}, actor)
        self.remove_orphan_artifacts()
        try:
            self.launch(record["run_id"])
        except Exception as exc:
            return self.records.update(record["run_id"], {
                "status": "error", "error": str(exc), "finished_at": now_iso(),
            })
        return record

    def remove_orphan_artifacts(self) -> list[str]:
        """Remove evidence whose record is gone; active runs are always retained."""
        from management_common.directory.cleanup_store import get_directory_cleanup_store
        queue = get_directory_cleanup_store()
        try:
            candidates = [path for path in self.run_root.iterdir()
                          if re.fullmatch(r'testrun_[0-9a-f]{16}', path.name)]
        except FileNotFoundError:
            return []
        if not candidates:
            return []
        # Records commit before any executor can create its evidence directory.
        with self.records.db.transaction() as connection:
            known = {row[0] for row in connection.execute(
                "SELECT run_id FROM runs WHERE deployment=%s AND run_id=ANY(%s)",
                (self.records.deployment, [path.name for path in candidates]),
            )}
            orphans = [(path.name, path) for path in candidates if path.name not in known]
            for name, path in orphans:
                enqueue_directory_cleanup(path.absolute(), owner_id=name, operation_id='orphan:' + name,
                                          actor='directory-retention', connection=connection)
        removed = [name for name, _ in orphans]
        for name in set(removed):
            queue.advance_owner(name)
        return removed

    def recover(self, run_ids: set[str] | None = None) -> list[str]:
        """Close local runs whose executor is gone and relaunch an executor for every other unowned run.

        Runs once when Web starts (after a host restart no unit survives) and
        whenever a reader finds a run without a live executor. A relaunched
        executor takes a TAU Campaign over; the unit name admits one executor
        per run, so a launch for a run whose unit is still active fails harmlessly.
        """
        launched = []
        for run_id in self.records.recover_unowned(run_ids):
            now = time.monotonic()
            with self._lock:
                last = self._launched_at.get(run_id)
                if last is not None and now - last < RELAUNCH_SECONDS:
                    continue
                self._launched_at[run_id] = now
            try:
                self.launch(run_id)
            except Exception as exc:  # noqa: BLE001 - a later reader retries
                LOGGER.warning("Test executor relaunch failed for %s: %s", run_id, exc)
                continue
            launched.append(run_id)
        return launched

    def get(self, run_id: str, actor: str) -> dict[str, Any]:
        if not actor:
            raise PermissionError("需要已认证用户")
        record = self.records.get(run_id)
        if record.get("status") not in TERMINAL and not _executor_alive(record):
            self.recover({run_id})
            record = self.records.get(run_id)
        if is_tau_run(record):
            record["usage_summary"] = report_counts(record.get("results") or [])
        from management_portal import permission_system
        return {**record, "can_cancel": permission_system.allows(actor, "CancelTestRun", {"run_id": run_id})}

    def cancel(self, run_id: str, actor: str) -> dict[str, Any]:
        record = self.get(run_id, actor)
        if not record["can_cancel"]:
            raise PermissionError("无权取消测试运行")
        if record.get("status") in TERMINAL:
            return record
        # The executor sees the persisted request and stops its work.
        return self.records.request_cancel(run_id)

    def delete_reports(self, run_ids: list[str], actor: str) -> dict[str, Any]:
        if not actor:
            raise PermissionError("需要已认证用户")
        from management_common.directory.cleanup_store import get_directory_cleanup_store
        deleted = self.records.delete_many(run_ids, run_root=self.run_root)
        queue = get_directory_cleanup_store()
        outcomes = [row for run_id in set(run_ids) for row in queue.advance_owner(run_id)]
        artifact_warnings = [f"运行产物清理失败：{row['owner_id']}（{row['last_error']}）"
                             for row in outcomes if row['status'] != 'completed' and row['owner_id'] in run_ids]
        return {
            "schema": "tfi.test-run-deletion",
            "deleted_run_ids": [str(item["run_id"]) for item in deleted],
            "deleted_count": len(deleted),
            "artifact_warnings": artifact_warnings,
        }


def maintain_run_records(report: dict, *, now=None, test_roots=None) -> None:
    from management_common.resource.lifecycle import LifecycleStore
    from management_common.instance.manifest import instance_runtime_root
    from .run_cleanup import finish_closing_scopes

    # Allocation cleanup survives the seven-day evidence limit independently.
    for run_id in LifecycleStore().closing_runs():
        try:
            outcome = finish_closing_scopes(run_id)
            report['errors'].extend(outcome['errors'])
        except Exception as error:
            report['errors'].append(f'{run_id}: {error}')
    base = instance_runtime_root() / 'test-framework'
    if test_roots is None:
        with store().read() as connection:
            deployments = {row[0] for row in connection.execute("SELECT DISTINCT deployment FROM runs")}
        roots = {base / name for name in deployments if re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*', name)}
        roots.update(path.parent for path in base.glob('*/run-artifacts') if not path.parent.is_symlink())
    else:
        roots = test_roots
    for root in roots:
        try:
            root = Path(root)
            records = RunRecords(root)
            report['errors'].extend(records.finish_pending_cleanup()['errors'])
            report['tests'].extend(records.expire(root / 'run-artifacts', now=now))
            RunCoordinator(records, root / 'run-artifacts').remove_orphan_artifacts()
        except Exception as error:
            report['errors'].append(f'tests: {error}')
