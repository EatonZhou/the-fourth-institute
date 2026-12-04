'TAU Campaign driver: runs one TAU Campaign inside its Test executor unit.\n\nThe executor unit (``management_portal.features.test_framework.executor``) is started by Portal Web but\nlives outside it, so publishing and restarting Web never interrupts a\nCampaign. Cases act on the explicitly selected instance as ``test-actor``; the unit\nis not sandboxed. One thread per module group runs its cases in order, at\nmost ``max_parallel_modules`` groups at a time.\n\nA unit that ends before its Campaign (host restart, killed process) leaves the\nrun with a dead executor. Web relaunches the unit; the new executor takes the\nrun over and continues every module after its last result, waiting on a case\nalready submitted to a Resident instead of sending it again.\n'
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import time
from pathlib import Path
from typing import Any

from management_portal.resources.business_tasks import process_identity
from management_portal.features.test_framework.catalog import planned_source_changed
from management_portal.features.test_framework.compatibility import test_actor
from management_portal.features.test_framework.records import TERMINAL, RunRecords, aggregate_status, now_iso
from management_portal.features.test_framework.runner_adapters import RunnerAdapter, UnsupportedRunner, confirmed_delivery_rejection
from management_portal.features.test_framework.runner_ids import TAU_RUNNER_ID
from management_portal.features.test_framework.tau_limits import tau_max_parallel_modules
from management_portal.features.test_framework import slots
from management_portal.features.test_framework.tau_usage_report import report_counts, interrupted_report


def tau_adapter(state_root: Path) -> RunnerAdapter:
    """The TAU adapter of a Test executor, configured from its environment."""
    from management_portal.features.test_framework.runner_adapters import TauAdapter
    from management_portal.features.test_framework.tau import TauConfig
    from management_portal.features.test_framework.tau_residents import TauResidentAssignments

    residents = TauResidentAssignments(state_root / "tau-residents.json")

    def invoke_resident(**kwargs: Any) -> dict[str, Any]:
        from management_portal.features.test_framework.tau_runtime import invoke_configured_resident

        return invoke_configured_resident(residents, **kwargs)

    def resume_resident(**kwargs: Any) -> dict[str, Any]:
        from management_portal.society_service.resident.handoff import resume_and_wait

        return resume_and_wait(**kwargs)

    return TauAdapter(
        TauConfig.from_environment(), invoke_resident,
        assignments=residents, resume=resume_resident,
    )


def tau_report(record: dict[str, Any]) -> dict[str, Any]:
    results = list(record.get("results") or [])
    counts = report_counts(results)
    execution = record.get("plan", {}).get("execution", {})
    deployments = {
        str(((item.get("details") or {}).get("target_preflight") or {}).get("deployment") or "").strip()
        for item in results
    } - {""}
    target = next(iter(deployments)) if len(deployments) == 1 else "mixed" if deployments else "not_recorded"
    return {
        "schema": "tfi.portal-tau-report.v2",
        "campaign_id": record.get("run_id"),
        "status": record.get("status"),
        "started_at": record.get("started_at"),
        "finished_at": record.get("finished_at"),
        "summary": {
            "module_count": len(record.get("groups") or []),
            "case_count": len(results),
            **counts,
        },
        "execution": {
            "mode": execution.get("mode"),
            "max_parallel_modules": execution.get("max_parallel_modules"),
            "account": test_actor(),
            "target": target,
        },
        "modules": [
            {
                "module_id": group.get("module_id"),
                "status": group.get("status"),
                "error": group.get("error"),
                "cleanup": group.get("cleanup", {}),
                "cases": sorted(group.get("results") or [], key=lambda item: item.get("item_index", 0)),
            }
            for group in record.get("groups") or []
        ],
    }


class TauCampaignExecutor:
    """Executes the module groups of one claimed TAU Campaign and publishes its report."""

    def __init__(self, records: RunRecords, run_root: Path, adapter: RunnerAdapter):
        self.records = records
        self.run_root = run_root
        self.adapter = adapter

    def run(self, run_id: str) -> str:
        record = self.records.claim(run_id, process_identity())
        if record is None:
            return ""
        run_dir = self.run_root / run_id
        status, error = "reported", ""
        try:
            run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            selected = record["plan"]["selected"]
            group_specs = record["plan"].get("execution", {}).get("groups") or []
            group_records = {
                str(group.get("group_id") or ""): group
                for group in record.get("groups") or []
            }
            # A taken-over Campaign continues only the modules that have not finished.
            pending_specs = [
                group for group in group_specs
                if group_records.get(str(group.get("group_id") or ""), {}).get("status") not in TERMINAL
                or group_records.get(str(group.get("group_id") or ""), {}).get("active_invocation")
            ]
            pending_specs.sort(key=lambda group: not bool(
                group_records.get(str(group.get("group_id") or ""), {}).get("active_invocation")
            ))
            outcomes: list[tuple[str, str]] = [
                (str(group.get("status") or "error"), str(group.get("error") or ""))
                for group in group_records.values()
                if group.get("status") in TERMINAL and not group.get("active_invocation")
            ]
            if pending_specs:
                execution = record["plan"].get("execution", {})
                try:
                    limit = int(execution.get("max_parallel_modules"))
                except (TypeError, ValueError):
                    limit = tau_max_parallel_modules()
                workers = min(len(pending_specs), max(1, limit))
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix=f"tau-{run_id}") as pool:
                    futures = [
                        pool.submit(self._execute_group_with_slot, run_id, group, selected, run_dir,
                                    str(record.get("created_by") or ""))
                        for group in pending_specs
                    ]
                    outcomes.extend(future.result() for future in as_completed(futures))
            status = aggregate_status([item[0] for item in outcomes]) if outcomes else "reported"
            error = "；".join(item[1] for item in outcomes if item[1])
        except Exception as exc:
            status, error = "error", str(exc)
        if any(group.get("active_invocation") for group in self.records.get(run_id).get("groups") or []):
            # An observation failure cannot finalize a Campaign that still owns
            # an unresolved submission/input. A later executor resumes that ID.
            status = "cancelling" if self._is_cancelled(run_id) else "running"
        final_patch: dict[str, Any] = {
            "status": status,
            "error": error,
            "finished_at": now_iso() if status in TERMINAL else "",
        }
        if status in TERMINAL:
            final_patch.update(current_case_id="", active_case_ids=[])
            self._report_unstarted_cases(run_id, status, error)
        final_patch["report"] = tau_report({**self.records.get(run_id), **final_patch})
        # Publish the terminal status and its report in one record update so
        # readers can never observe "finished" without the final report.
        self.records.update(run_id, final_patch)
        return status

    def _report_unstarted_cases(self, run_id: str, status: str, error: str) -> None:
        """Every planned case gets an honest report, including cases never submitted."""
        record = self.records.get(run_id)
        selected = record["plan"]["selected"]
        groups = {group["group_id"]: group for group in record.get("groups") or []}
        for spec in record["plan"].get("execution", {}).get("groups") or []:
            group_id = spec["group_id"]
            group = groups.get(group_id, {})
            completed = {int(result.get("item_index", -1)) for result in group.get("results") or []}
            for index in spec.get("item_indexes") or []:
                if int(index) in completed:
                    continue
                item = selected[int(index)]
                reason = str(group.get("error") or error or (
                    "运行已取消，本用例尚未开始" if status == "cancelled" else "前序工作结束后未启动本用例"))
                lifecycle = "cancelled" if status == "cancelled" else "unsupported"
                self.records.append_result(run_id, group_id, {
                    "case_id": item["case_id"], "implementation_id": item["implementation"]["id"],
                    "runner": TAU_RUNNER_ID, "module_id": str(item.get("module") or ""),
                    "group_id": group_id, "item_index": int(index), "status": lifecycle,
                    "returncode": None,
                    "details": interrupted_report(lifecycle, {"summary": reason}, started=False),
                })

    def _append_group(self, run_id: str, group_id: str, text: str) -> None:
        self.records.append_output(run_id, text, group_id=group_id)

    def _is_cancelled(self, run_id: str) -> bool:
        # Web persists a cancellation in the record; this process only reads it.
        try:
            return self.records.get(run_id).get("status") == "cancelling"
        except (KeyError, RuntimeError):
            return False

    @staticmethod
    def _verify_source(item: dict[str, Any]) -> None:
        if planned_source_changed(item):
            raise RuntimeError(f"运行计划对应的源码已变化：{item['implementation']['source']}")

    def _execute_group_with_slot(
        self, run_id: str, group_spec: dict[str, Any], selected: list[dict[str, Any]],
        run_dir: Path, actor: str,
    ) -> tuple[str, str]:
        group_id = str(group_spec["group_id"])
        self.records.update_group(run_id, group_id, {"status": "queued"}, preserve_delivery_settlement=True)
        # Every campaign uses the same Resident for a module. Keep its entire
        # invocation and cleanup together, even when several campaigns run.
        def reserved():
            holders = self.records.invocation_holders()
            if (run_id, group_id) in holders:
                return False
            # A saved invocation outlives its executor's file locks. Resume it
            # before sending a fresh case to that Resident or taking capacity
            # needed by a queued resumption in another module.
            return any(owner_group == group_id or status == "queued"
                       for (_, owner_group), status in holders.items())

        while True:
            if (self._is_cancelled(run_id)
                    and (run_id, group_id) not in self.records.invocation_holders()):
                record = self.records.update_group(run_id, group_id, {"status": "cancelled"},
                                                   preserve_delivery_settlement=True)
                group = next(item for item in record["groups"] if item["group_id"] == group_id)
                if group.get("delivery_settlement"):
                    return group["status"], group.get("error", "")
                return "cancelled", ""
            if reserved():
                time.sleep(1)
                continue
            with slots.exclusive(f"tau-module:{group_spec['module_id']}",
                                 stop=lambda: self._is_cancelled(run_id) or reserved()) as acquired:
                if not acquired or reserved():
                    continue
                group = next(item for item in self.records.get(run_id)["groups"] if item["group_id"] == group_id)
                if group.get("delivery_settlement"):
                    return group["status"], group.get("error", "")
                try:
                    self._recover_module_cleanup(run_id, group_id)
                except Exception as exc:
                    error = f"前次 TAU 资源清理尚未完成：{exc}"
                    self.records.update_group(run_id, group_id, {"status": "error", "error": error})
                    return "error", error
                return self._execute_group(run_id, group_spec, selected, run_dir, actor)

    def _recover_module_cleanup(self, run_id: str, group_id: str) -> None:
        """Finish failed fixture cleanup before reusing a module's Resident."""
        cleanup = getattr(self.adapter, "cleanup", None)
        if not callable(cleanup):
            return
        for previous_id in sorted(self.records.run_ids() - {run_id}):
            try:
                previous = self.records.get(previous_id)
            except KeyError:
                # Terminal reports can be deleted or expire while we scan.
                continue
            for group in previous.get("groups") or []:
                if group.get("group_id") != group_id:
                    continue
                if previous.get("status") not in TERMINAL and group.get("status") not in TERMINAL:
                    continue
                for result in group.get("results") or []:
                    case_dir, pending = self._case_cleanup(previous_id, group_id, result)
                    if not pending:
                        continue
                    cleanup(run_dir=case_dir, emit=lambda text: self._append_group(run_id, group_id, text))
                    self._append_group(run_id, group_id, f"已补完前次测试的资源清理：{previous_id}/{result['case_id']}\n")

    def _case_cleanup(self, run_id: str, group_id: str, result: dict[str, Any]) -> tuple[Path, bool]:
        case_dir = self.run_root / run_id / group_id.replace(":", "-").replace("/", "-") / result["case_id"]
        details = result.get("details") or {}
        receipt = details.get("framework_cleanup")
        receipt_path = case_dir / "framework-helper-cleanup.json"
        # Even if cleanup raised before returning, its journal may have a receipt.
        if receipt_path.exists():
            receipt = json.loads(receipt_path.read_text())
        pending = not receipt.get("complete") if isinstance(receipt, dict) else bool(details.get("cleanup_error"))
        return case_dir, pending

    def settle_rejected_delivery(self, run_id: str, group_id: str, case_id: str,
                                 request_id: str, *, actor: str) -> dict[str, Any]:
        """Record a provably rejected workflow delivery without invoking a case."""
        from management_portal.society_service.resident.handoff import resolve_invocation_submission
        from management_portal.features.test_framework.tau_residents import TAU_ACTOR

        def read_scope():
            record = self.records.get(run_id)
            if not actor or record.get("created_by") != actor:
                raise PermissionError("只有原运行发起者可以结算 TAU 投递失败")
            group = next((item for item in record["groups"] if item["group_id"] == group_id), None)
            if not group or group.get("runner") != TAU_RUNNER_ID:
                raise KeyError(f"未知 TAU 模块组：{group_id}")
            prior = group.get("delivery_settlement")
            if prior and (prior["case_id"] != case_id or prior["request_id"] != request_id):
                raise ValueError("TAU 模块组已针对其他调用结算")
            return record, group

        _, original_group = read_scope()
        if prior := original_group.get("delivery_settlement"):
            return prior
        module_id = original_group["module_id"]
        with slots.exclusive(f"tau-module:{module_id}", stop=lambda: True) as acquired:
            if not acquired or any(owner_run != run_id and owner_group == group_id
                                   for owner_run, owner_group in self.records.invocation_holders()):
                raise ValueError("TAU 模块正在执行或由其他运行占用")
            record, group = read_scope()
            if prior := group.get("delivery_settlement"):
                return prior
            handle = group.get("active_invocation") or {}
            binding_keys = (
                "resident_id", "lineage_id", "event_source_id", "effect_id",
                "event_id", "trigger_path_id", "request_id", "idempotency_key",
            )
            if (record.get("status") != "running" or group.get("status") != "running"
                    or group.get("current_case_id") != case_id or handle.get("case_id") != case_id
                    or not request_id or handle.get("request_id") != request_id
                    or handle.get("instruction") != "TriggerEvent"
                    or handle.get("submission_state") != "pending" or handle.get("message_id")
                    or not all(isinstance(handle.get(key), str) and handle[key] for key in binding_keys)):
                raise ValueError("原 TAU 调用不匹配或不处于待结算状态")
            spec = next(item for item in record["plan"]["execution"]["groups"] if item["group_id"] == group_id)
            selected = record["plan"]["selected"]
            matches = [index for index in spec["item_indexes"] if selected[index]["case_id"] == case_id]
            if len(matches) != 1 or any(item.get("case_id") == case_id for item in group["results"]):
                raise ValueError("原 TAU 计划用例不唯一或已有结果")
            index = matches[0]
            item = selected[index]
            case_dir = self.run_root / run_id / group_id.replace(":", "-").replace("/", "-") / item["case_id"]
            try:
                snapshot = json.loads((case_dir / "tau-invocation.json").read_text())
            except (OSError, ValueError) as exc:
                raise ValueError("无法核验原 TAU 调用快照") from exc
            if not isinstance(snapshot, dict) or not isinstance(snapshot.get("handle"), dict):
                raise ValueError("原 TAU 调用快照格式不正确")
            saved = snapshot["handle"]
            if (snapshot.get("safe_to_cleanup") is not False
                    or any(saved.get(key) != handle.get(key) for key in
                           (*binding_keys, "instruction", "instruction_id", "submission_state", "message_id"))):
                raise ValueError("原 TAU 调用与快照不一致")
            # The Run requester authorizes this record update. The read alone
            # uses the same configured TAU actor as the original resolver.
            proof = resolve_invocation_submission(actor=TAU_ACTOR, handle=dict(handle))
            if (not confirmed_delivery_rejection(proof)
                    or proof.get("instruction") != "TriggerEvent"
                    or any(proof.get(key) != handle[key] for key in binding_keys)
                    or (handle.get("instruction_id") and proof["instruction_id"] != handle["instruction_id"])):
                raise ValueError("原 TAU 调用缺少可核验的投递前拒绝证据")
            reason = proof.get("submission_reason") or proof["submission_failure_code"]
            receipt = {
                "run_id": run_id, "group_id": group_id, "case_id": case_id, "request_id": request_id,
                "actor": actor, "settled_at": now_iso(), "status": "error",
                "case_started_at_epoch": group.get("case_started_at_epoch"),
                "previous_group_error": group.get("error"), "delivery": proof,
            }
            details = interrupted_report("error", {
                "summary": reason, "issues": [reason], "input_submitted": False, "conversation": proof,
                **({"target_preflight": handle["target_preflight"]} if handle.get("target_preflight") else {}),
            }, started=False)
            result = {
                "case_id": case_id, "implementation_id": item["implementation"]["id"], "runner": TAU_RUNNER_ID,
                "module_id": module_id, "group_id": group_id, "item_index": index, "status": "error",
                "returncode": None, "details": details,
            }
            updated = self.records.apply_progress(
                run_id, output={}, results=[(group_id, result)],
                groups={group_id: {"status": "error", "current_case_id": "", "active_invocation": {},
                                   "delivery_settlement": receipt}},
                expected_active_invocations={group_id: handle},
            )
            return next(item["delivery_settlement"] for item in updated["groups"] if item["group_id"] == group_id)

    def _retry_case_cleanup(self, run_id, group_id, group, case_id):
        from hashlib import sha256
        from management_common.file.permissions import atomic_write_private_bytes
        from management_common.resource.lifecycle import LifecycleStore
        from .tau_residents import TAU_ACTOR

        case = next((r for r in group["results"] if r["case_id"] == case_id), None)
        if case is None or Path(case_id).name != case_id:
            raise KeyError(f"该模块无此原用例：{case_id}")
        root, pending = self._case_cleanup(run_id, group_id, case)
        scope_id = sha256(str(root.resolve()).encode()).hexdigest()
        store = LifecycleStore()
        scope = store.scope(scope_id)
        if (not scope or (scope['run_id'], scope['case_id'], scope['actor']) != (run_id, case_id, TAU_ACTOR)
                or scope['state'] not in {'closing', 'complete'}):
            raise ValueError("用例原生命周期未就绪")
        receipt = root / 'framework-helper-cleanup.json'
        if receipt.is_symlink() or not receipt.is_file() or not self.adapter.cleanup_ready(run_dir=root):
            raise ValueError("用例原调用或清理回执尚未就绪")
        if pending:
            original = root / 'framework-helper-cleanup.before-recovery.json'
            if original.is_symlink():
                raise ValueError("清理回执不能是符号链接")
            if not original.exists():
                atomic_write_private_bytes(original, receipt.read_bytes())
            self.adapter.cleanup(run_dir=root, emit=lambda _: None)
        result = json.loads(receipt.read_bytes())
        if result.get('complete') is not True or store.scope(scope_id)['state'] != 'complete' or store.pending(scope_id):
            raise ValueError("原用例夹具仍有待清理项")
        wall = (result.get('fixtures') or {}).get('wall_unregister_receipts', [])
        if not wall and (root / 'wall-registration.json').is_file():
            # A legacy adapter may already have closed this scope. Attach the
            # domain proof without rewriting its original cleanup receipt.
            from .tau_fixtures import release_scoped_wall
            wall = release_scoped_wall(store, store.scope(scope_id), root=root)
        return {'run_id': run_id, 'group_id': group_id, 'case_id': case_id,
                'scope_id': scope_id, 'status': 'complete', 'receipt': result,
                'wall_unregister_receipts': wall}

    def retry_team_cleanup(self, run_id: str, group_id: str, *, actor: str, case_id: str | None = None) -> dict[str, Any]:
        """Recover one terminal group's own team journal without resuming its cases."""
        def read_scope():
            record = self.records.get(run_id)
            if not actor or record.get("created_by") != actor:
                raise PermissionError("只有原运行发起者可以重试 TAU 团队清理")
            spec = next((item for item in record["plan"].get("execution", {}).get("groups", [])
                         if item["group_id"] == group_id and item.get("runner") == TAU_RUNNER_ID), None)
            group = next((item for item in record.get("groups") or [] if item["group_id"] == group_id), None)
            if spec is None or group is None:
                raise KeyError(f"未知 TAU 模块组：{group_id}")
            if group.get("status") not in TERMINAL or group.get("active_invocation"):
                raise ValueError("TAU 模块组尚未结束或仍有未决调用")
            if case_id is None and any(self._case_cleanup(run_id, group_id, item)[1] for item in group.get("results") or []):
                raise ValueError("该 TAU 模块组的用例资源清理尚未完成")
            return record, spec, group

        _, spec, _ = read_scope()
        with slots.exclusive(f"tau-module:{spec['module_id']}", stop=lambda: True) as acquired:
            if not acquired or any(owner_group == group_id for _, owner_group in self.records.invocation_holders()):
                raise ValueError("TAU 模块存在未决调用或正由另一执行者使用")
            record, spec, group = read_scope()
            if case_id is not None:
                return self._retry_case_cleanup(run_id, group_id, group, case_id)
            module_id = spec["module_id"]
            original = (group.get("cleanup", {}).get("modules") or {}).get(module_id) or {}
            if original.get("status") != "error":
                raise ValueError("该 TAU 模块组没有失败的团队清理记录")
            finalizer = getattr(self.adapter, "finalize_group", None)
            if not callable(finalizer):
                raise ValueError("当前 TAU 执行器不支持团队清理")
            prior = group.get("cleanup_recovery") or {}
            if prior.get("status") == "complete":
                return prior
            recovery = {
                "run_id": run_id, "group_id": group_id, "actor": actor,
                "status": "running", "started_at": now_iso(), "executor": process_identity(),
                "modules": {},
            }
            self.records.update_group(run_id, group_id, {"cleanup_recovery": recovery})
            try:
                cleanup = self._finalize_team(
                    finalizer, run_id, module_id, record["plan"]["selected"],
                    self.run_root / run_id, emit=lambda _: None,
                )
                recovery["modules"][module_id] = cleanup
                recovery["status"] = cleanup["status"]
            finally:
                if recovery["status"] == "running":
                    recovery["status"] = "error"
                recovery["finished_at"] = now_iso()
                recovery.pop("executor")
                updated = self.records.update_group(run_id, group_id, {"cleanup_recovery": recovery})
            return next(item["cleanup_recovery"] for item in updated["groups"] if item["group_id"] == group_id)

    def _execute_group(
        self,
        run_id: str,
        group_spec: dict[str, Any],
        selected: list[dict[str, Any]],
        run_dir: Path,
        actor: str,
    ) -> tuple[str, str]:
        group_id = str(group_spec["group_id"])
        group_record = next(
            (item for item in self.records.get(run_id).get("groups") or [] if item.get("group_id") == group_id),
            {},
        )
        prior_results = list(group_record.get("results") or [])
        prior_statuses = [str(item.get("status") or "") for item in prior_results]
        status = aggregate_status(prior_statuses) if prior_statuses else "reported"
        error = ""
        self.records.update_group(run_id, group_id, {"status": "running", "error": ""})
        try:
            for item_index in group_spec.get("item_indexes") or []:
                if any(int(result.get("item_index", -1)) == int(item_index) for result in prior_results):
                    continue
                item = selected[int(item_index)]
                if str(item["runner"]["id"]) != TAU_RUNNER_ID:
                    raise UnsupportedRunner(f"TAU Campaign 不执行 Runner {item['runner']['id']!r}")
                active_invocation = group_record.get("active_invocation")
                resume_confirmed = (
                    isinstance(active_invocation, dict)
                    and active_invocation.get("case_id") == item.get("case_id")
                    and all(active_invocation.get(key) for key in ("resident_id", "lineage_id"))
                    and any(active_invocation.get(key) for key in ("message_id", "request_id", "instruction_id", "trigger_path_id"))
                )
                # A case already with a Resident still goes to the adapter, which
                # withdraws that Resident input when the Campaign is cancelled.
                if self._is_cancelled(run_id) and not resume_confirmed:
                    status = "cancelled"
                    break
                if not resume_confirmed:
                    self._verify_source(item)
                case_started_at = (
                    group_record.get("case_started_at_epoch")
                    if group_record.get("current_case_id") == item["case_id"] else None
                )
                if not isinstance(case_started_at, (int, float)) or case_started_at <= 0:
                    case_started_at = datetime.now(timezone.utc).timestamp()
                self.records.update_group(run_id, group_id, {
                    "current_case_id": item["case_id"], "case_started_at_epoch": case_started_at,
                })
                self._append_group(run_id, group_id, f"\n[{item['case_title']}] {item['runner']['id']}\n")
                case_dir = run_dir / group_id.replace(":", "-").replace("/", "-") / str(item["case_id"])
                case_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                planned = dict(item)
                planned["_started_at_epoch"] = case_started_at
                if resume_confirmed:
                    planned["_resume_invocation"] = active_invocation
                cleanup_result = None
                cleanup_error = ''
                try:
                    outcome = self.adapter.execute(
                        run_id=run_id,
                        planned=planned,
                        run_dir=case_dir,
                        actor=actor,
                        emit=lambda chunk: self._append_group(run_id, group_id, chunk),
                        cancelled=lambda: self._is_cancelled(run_id),
                        on_submitted=lambda handle: self.records.update_group(
                            run_id,
                            group_id,
                            {"active_invocation": {**dict(handle), "case_id": item["case_id"]}},
                        ),
                    )
                finally:
                    cleanup = getattr(self.adapter, "cleanup", None)
                    ready = getattr(self.adapter, "cleanup_ready", None)
                    if callable(cleanup) and (not callable(ready) or ready(run_dir=case_dir)):
                        try:
                            cleanup_result = cleanup(
                                run_dir=case_dir,
                                emit=lambda chunk: self._append_group(run_id, group_id, chunk),
                            )
                        except Exception as exc:
                            cleanup_error = str(exc)
                            self._append_group(run_id, group_id, f"测试清理失败：{exc}\n")
                if outcome.status == "pending":
                    status = "running"
                    error = str(outcome.details.get("observation_error") or outcome.details.get("summary") or "")
                    self.records.update_group(run_id, group_id, {"error": error})
                    break
                if cleanup_error:
                    outcome = type(outcome)(status='error', returncode=outcome.returncode,
                                            details={**outcome.details, 'cleanup_error': cleanup_error})
                if isinstance(cleanup_result, dict):
                    outcome.details["framework_cleanup"] = cleanup_result
                    evidence = outcome.details.setdefault("evidence", [])
                    cleanup_evidence = str(cleanup_result.get("evidence") or "").strip()
                    if cleanup_evidence and cleanup_evidence not in evidence:
                        evidence.append(cleanup_evidence)
                retain = getattr(self.adapter, "retain_observations", None)
                if callable(retain):
                    retain(run_dir=case_dir, details=outcome.details)
                item_status = outcome.status
                if item_status not in TERMINAL:
                    raise RuntimeError(f"Runner 返回了无效的终态：{item_status}")
                details = interrupted_report(item_status, dict(outcome.details),
                                             started=outcome.details.get("input_submitted"))
                result = {
                    "case_id": item["case_id"],
                    "implementation_id": item["implementation"]["id"],
                    "runner": item["runner"]["id"],
                    "module_id": str(item.get("module") or ""),
                    "group_id": group_id,
                    "item_index": int(item_index),
                    "status": item_status,
                    "returncode": outcome.returncode,
                    **({"details": details} if details else {}),
                }
                self.records.append_result(run_id, group_id, result)
                self.records.update_group(run_id, group_id, {"active_invocation": {}, "case_started_at_epoch": 0})
                if cleanup_error:
                    # An unfinished resource lifecycle cannot accept the module's
                    # next case, regardless of its continuation policy.
                    status = "error"
                    error = f"测试资源清理尚未完成，停止本模块后续用例：{cleanup_error}"
                    break
                if item_status != "reported":
                    status = item_status
                    if not group_spec.get("continue_on_failure"):
                        break
        except UnsupportedRunner as exc:
            status, error = "unsupported", str(exc)
        except Exception as exc:
            status, error = "error", str(exc)
        finally:
            current_group = next((group for group in self.records.get(run_id).get("groups") or []
                                  if group.get("group_id") == group_id), {})
            unresolved = bool(current_group.get("active_invocation"))
            if unresolved:
                status = "running"
            else:
                status, error = self._finalize_modules(run_id, group_id, group_spec, selected, run_dir, status, error)
            self.records.update_group(
                run_id,
                group_id,
                {"status": status, "error": error,
                 "current_case_id": current_group.get("current_case_id", "") if unresolved else ""},
            )
        return status, error

    def _finalize_modules(
        self,
        run_id: str,
        group_id: str,
        group_spec: dict[str, Any],
        selected: list[dict[str, Any]],
        run_dir: Path,
        status: str,
        error: str,
    ) -> tuple[str, str]:
        """Remove the temporary teams of every module the group touched; a failed removal is an error."""
        finalizer = getattr(self.adapter, "finalize_group", None)
        if not callable(finalizer):
            return status, error
        modules = list(dict.fromkeys(
            str(selected[int(index)]["module"])
            for index in group_spec.get("item_indexes") or []
            if selected[int(index)]["runner"]["id"] == TAU_RUNNER_ID
        ))
        cleanup_results: dict[str, dict[str, Any]] = {}
        for module_id in modules:
            self.records.update_group(run_id, group_id, {
                "cleanup": {"status": "running", "modules": cleanup_results},
            })
            cleanup = self._finalize_team(finalizer, run_id, module_id, selected, run_dir,
                                          emit=lambda chunk: self._append_group(run_id, group_id, chunk))
            cleanup_results[module_id] = cleanup
            if cleanup["status"] == "error":
                message = f"TAU 团队回收失败：{module_id}: {cleanup['error']}"
                error = "；".join(value for value in (error, message) if value)
                status = "error"
                self._append_group(run_id, group_id, message + "\n")
        if cleanup_results:
            self.records.update_group(run_id, group_id, {"cleanup": {
                "status": "complete" if all(result.get("status") == "complete" for result in cleanup_results.values()) else "error",
                "modules": cleanup_results,
            }})
        return status, error

    @staticmethod
    def _finalize_team(finalizer, run_id, module_id, selected, run_dir, *, emit):
        cleanup = {}
        try:
            cleanup = finalizer(
                run_id=run_id, module_id=module_id, run_dir=run_dir / "team-cleanup" / module_id, emit=emit,
                lineage_fixtures={
                    item["case_id"]: item["implementation"]["lineage_fixture"]
                    for item in selected
                    if item["module"] == module_id and item["runner"]["id"] == TAU_RUNNER_ID
                    and item["implementation"].get("lineage_fixture")
                },
            )
            if cleanup.get("status") == "complete":
                return cleanup
            error = "；".join(cleanup.get("errors") or ["临时团队清理未完成"])
        except Exception as exc:
            error = str(exc)
        return {**(cleanup if isinstance(cleanup, dict) else {}), "status": "error", "error": error}
