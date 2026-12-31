"""Resident instructions (decision_d19b9909a674)."""
from __future__ import annotations

import logging
from typing import Any

from management_portal.hatg.contracts import InstructionError, invalid
from management_portal.hatg.catalog.resident import SETTINGS_FIELDS
from management_portal.hatg.kernel import Invocation
from management_portal.society_service.resident_context.evidence import SUMMARY_FIELDS

from .. import execution_client
from .common import (
    lineage_branches,
    lineage_of_resident,
    lineage_resident_nodes,
    lineage_resident_workspaces,
    placement,
    protocol,
    store,
)
from ..lineage import aggregate as lineage_aggregate

LOGGER = logging.getLogger(__name__)


def _family_to_join(lineage_id: str, inv: Invocation) -> str:
    """The Family a Resident this call creates joins, checked before anything is created (decision_44cf587c1721)."""

    from management_portal.society_service.family import familize as family_familize

    requested = str(inv.argument("family_id") or "")
    lineage = lineage_aggregate.read_lineage(lineage_id, actor=inv.caller, include_runtime=False)
    try:
        instance = family_familize.family_for_new_resident(lineage, inv.caller, requested)
    except ValueError as exc:
        raise invalid(str(exc)) from exc
    return instance["family"]["resource_id"] if instance else ""


def create_resident(inv: Invocation) -> dict[str, Any]:
    lineage_id = inv.argument("lineage_id")
    family = _family_to_join(lineage_id, inv)
    provider, selected_account = inv.argument("provider"), inv.argument("account_id")
    settings = dict(inv.argument("settings") or {})
    if selected_account and not provider:
        raise invalid("选择账号时需要指定后端")
    payload: dict[str, Any] = {
        "title": inv.argument("title"),
        "backend": provider,
        "family_id": family,
        **placement(inv, lineage_id),
    }
    if selected_account:
        payload["backend_route_id"] = selected_account
        settings.setdefault("account_selection", "fixed")
    if settings:
        payload["runtime_settings"] = settings
    if inv.argument("reporting") is not None:
        payload["reporting"] = inv.argument("reporting")
    if inv.argument("workspace_paths"):
        payload["workspace_paths"] = inv.argument("workspace_paths")
    result = lineage_resident_nodes().create_lineage_resident(lineage_id, payload, inv.caller)
    resident = result.get("resident") or {}
    resident_id = str(resident.get("resident_id") or (result.get("node") or {}).get("id") or "")
    return {
        "resident_id": resident_id,
        "lineage_id": lineage_id,
        **({"family_id": family} if family else {}),
    }


def _family_role(resident_id: str) -> str:
    from management_portal.society_service.family import facade as family_facade
    from management_portal.society_service.resident import record_domain as resident_record_domain

    record = resident_record_domain.find_resident(resident_id) or {}
    if family_facade.is_facade(record):
        return "facade"
    return "steward" if family_facade.is_steward(record) else ""


def _family_lineage(resident_id: str) -> dict[str, Any]:
    """The Lineage a Family role is looked up in; the caller's access is checked by the instruction itself."""

    return lineage_aggregate.read_lineage_state(lineage_of_resident(resident_id))


def _facade_router(facade_id: str) -> str:
    """A facade never runs; its settings are its Family's Router Resident's (decision_44cf587c1721)."""

    from management_portal.society_service.family import familize as family_familize

    router = family_familize.router_of_facade(_family_lineage(facade_id), facade_id)
    if not router:
        raise InstructionError("instruction.conflict", "这个 Family 还没有 Router Resident")
    return router


def fork_resident(inv: Invocation) -> dict[str, Any]:
    source = inv.argument("source_resident_id")
    if _family_role(source) == "facade":
        raise InstructionError("instruction.conflict", "Family 门面不能 Fork；请 Fork 具体的成员")
    lineage_id = inv.argument("lineage_id")
    family = _family_to_join(lineage_id, inv)
    fork_mode = inv.argument("fork_mode") or "full"
    if fork_mode == "message" and not inv.argument("message"):
        raise invalid("fork_mode=message 需要 message")
    payload: dict[str, Any] = {
        "source": source,
        "fork_mode": fork_mode,
        "family_id": family,
        **placement(inv, lineage_id),
    }
    for name in ("context_source_resident_id", "message", "recent_rounds", "settings", "reporting"):
        if inv.argument(name) is not None:
            payload[name] = inv.argument(name)
    if inv.argument("title"):
        payload["child_title"] = inv.argument("title")
    if inv.argument("provider"):
        payload["provider"] = inv.argument("provider")
    account = inv.argument("account_id")
    if account:
        payload["backend_route_id"] = account
    if inv.idempotency_key:
        payload["idempotency_key"] = inv.idempotency_key
    result = lineage_branches().fork_lineage_resident(lineage_id, payload, inv.caller, include_lineage=False)
    resident_id = str((result.get("created_resident") or {}).get("id") or "")
    return {
        "resident_id": resident_id,
        "lineage_id": lineage_id,
        "inheritance_edge_id": str((result.get("inheritance_edge") or {}).get("id") or ""),
        "created": bool(result.get("created", True)),
        **({"family_id": family} if family else {}),
    }


def promote_seed(inv: Invocation) -> dict[str, Any]:
    seed_id = inv.argument("seed_id")
    lineage_id = inv.argument("lineage_id")
    payload = {"seed_id": seed_id}
    if inv.argument("title"):
        payload["child_title"] = inv.argument("title")
    if inv.argument("purpose"):
        payload["action_purpose"] = inv.argument("purpose")
    result = lineage_branches().promote_seed_node(lineage_id, payload, inv.caller)
    resident = result.get("resident") or {}
    resident_id = str(resident.get("id") or "")
    edge = next(
        (
            item for item in (result.get("lineage") or {}).get("edges") or []
            if item.get("type") == "inheritance" and item.get("target") == resident_id
        ),
        {},
    )
    return {
        "resident_id": resident_id,
        "inheritance_edge_id": str(edge.get("id") or ""),
        "candidate_path": str(result.get("candidate_path") or ""),
    }


def get_resident_initialization(inv: Invocation) -> dict[str, Any]:
    from ..resident.initialization import view
    return view(inv.argument('resident_id'), inv.caller)


def retry_resident_initialization(inv: Invocation) -> dict[str, Any]:
    from ..resident.initialization import retry
    result = retry(inv.argument('resident_id'), inv.caller,
                   credits_consent=inv.argument('credits_consent'),
                   expected_initialization_id=inv.argument('expected_initialization_id') or '',
                   request_id=inv.idempotency_key)
    return {key: result[key] for key in ('resident_id', 'initialization_id', 'status', 'phase',
                                        'candidate_agent_id', 'candidate_binding_id')}


def get_resident(inv: Invocation) -> dict[str, Any]:
    resident_id = inv.argument("resident_id")
    return {"resident": protocol().get_resident(resident_id, inv.caller)}


def search_residents(inv: Invocation) -> dict[str, Any]:
    return protocol().search_residents(
        inv.caller,
        q=str(inv.argument("q") or ""),
        resident_ids=inv.argument("resident_ids"),
        can_send=inv.argument("can_send") is True,
        limit=int(inv.argument("limit") or 20),
    )


def update_resident(inv: Invocation) -> dict[str, Any]:
    resident_id = inv.argument("resident_id")
    lineage_id = inv.argument("lineage_id")
    avatar = inv.argument("avatar")
    description = inv.argument("description")
    if inv.argument("title") is None and avatar is None and description is None:
        raise invalid("名称、说明或头像至少提供一项")
    if description is not None and len(description) > 8000:
        raise invalid("Resident 说明最多 8000 字符")
    title = inv.argument("title")
    if title is not None:
        title = str(title).strip()
        if not title:
            raise invalid("title 不能为空")
    if title is not None or description is not None:
        payload = {"resident_id": resident_id, "title": title}
        if description is not None:
            payload["description"] = description
        lineage_resident_nodes().rename_lineage_resident(lineage_id, payload, inv.caller)
    saved = None
    if avatar is not None:
        # The source scope guard has already checked the Resident is in lineage_id.
        from management_portal.resources.avatar_uploads import change_avatar
        from management_portal.society_service.resident.avatar import resident_avatar_store

        try:
            saved = change_avatar(resident_avatar_store(), resident_id, avatar, inv.caller)
        except ValueError as exc:
            raise invalid(str(exc)) from exc
    resident = protocol().get_resident(resident_id, inv.caller)
    return {"resident": {**resident, "avatar": saved} if saved else resident}



def _discovery():
    from management_portal.society_service.resident_context.service import resident_context

    return resident_context()


def _summary_service_error(exc: Exception) -> InstructionError:
    if isinstance(exc, PermissionError):
        return InstructionError("instruction.forbidden", str(exc) or "调用者无权读取该 Resident 的摘要")
    if isinstance(exc, KeyError):
        return InstructionError("instruction.not_found", str(exc.args[0]) if exc.args else "没有该 Resident 的摘要")
    if isinstance(exc, ValueError):
        return invalid(str(exc))
    return InstructionError("instruction.owner_unavailable", f"Resident 摘要暂时不可用：{exc}", retryable=True)


def get_resident_summaries(inv: Invocation) -> dict[str, Any]:
    """Summaries are read with the caller's own read access; nothing is widened here."""

    resident_ids = list(dict.fromkeys(
        str(value or "").strip().lower()
        for value in inv.argument("resident_ids") or []
        if str(value or "").strip()
    ))
    if not resident_ids:
        raise invalid("resident_ids 不能为空")
    fields = [str(name) for name in inv.argument("fields") or [] if str(name or "").strip()]
    unknown = sorted(set(fields) - {*SUMMARY_FIELDS, "pending_requests"})
    if unknown:
        raise invalid(f"未知的摘要字段：{'、'.join(unknown)}")
    try:
        payload = _discovery().contexts(actor=inv.caller, resident_ids=resident_ids)
    except Exception as exc:  # noqa: BLE001 - every failure maps to one instruction error
        raise _summary_service_error(exc) from exc
    rows = {
        str(item.get("resident_id") or ""): item
        for item in payload.get("residents") or []
        if isinstance(item, dict)
    }
    maintenance = inv.argument("include_maintenance") is True
    views: dict[str, dict[str, Any]] = {}
    if maintenance:
        from ..resident_context import work_summary
        # Every Resident with a context row was already authorized for this caller by ``contexts``.
        try:
            views = work_summary.maintenance_views(inv.caller, resident_ids, visible=set(rows))
        except Exception as exc:  # noqa: BLE001 - every failure maps to one instruction error
            raise _summary_service_error(exc) from exc
    summaries: list[dict[str, Any]] = []
    unavailable: list[str] = []
    for resident_id in resident_ids:
        item = rows.get(resident_id)
        summary = item.get("summary") if isinstance(item, dict) and isinstance(item.get("summary"), dict) else None
        written = views.get(resident_id) or {}
        if not summary and not written:
            unavailable.append(resident_id)
            continue
        # The maintenance revision and layers must describe the same snapshot;
        # the discovery read may precede a concurrent summary write.
        summary = (written.get("summary") if written else summary) or {}
        item = item or written
        row = {
            "resident_id": resident_id,
            "title": str(item.get("title") or ""),
            "lineage_id": str(item.get("lineage_id") or ""),
            "summary": {name: summary[name] for name in SUMMARY_FIELDS
                        if name in summary and (not fields or name in fields)},
            "pending_requests": list(summary.get("pending_requests") or []),
            "summary_updated_at": str(written.get("updated_at") or item.get("summary_updated_at") or ""),
            "summary_stale": bool(item.get("summary_stale")),
        }
        if fields and "pending_requests" not in fields:
            row.pop("pending_requests")
        if written:
            row.update({key: written[key] for key in ("revision", "source_versions", "missing_message_ids", "pending_message_ids", "writer_id")})
            row.update({key: written[key] for key in ("layers", "maintenance", "consolidation", "reminder") if key in written})
        summaries.append(row)
    return {"summaries": summaries, "unavailable_resident_ids": unavailable}


def request_resident_summary_rebuild(inv: Invocation) -> dict[str, Any]:
    resident_id = str(inv.argument("resident_id") or "").strip().lower()
    reason = str(inv.argument("reason") or "manual").strip() or "manual"
    try:
        result = _discovery().request_rebuild(actor=inv.caller, resident_id=resident_id, reason=reason)
    except Exception as exc:  # noqa: BLE001 - every failure maps to one instruction error
        raise _summary_service_error(exc) from exc
    return {"resident_id": resident_id, "status": "queued" if result.get("queued") else "not_queued"}


def get_resident_summary_queue(inv: Invocation) -> dict[str, Any]:
    """Job counts for anyone: they carry no summary or evidence."""

    del inv
    try:
        return _discovery().summary_queue()
    except Exception as exc:  # noqa: BLE001
        raise _summary_service_error(exc) from exc


def _summary_writer(inv: Invocation) -> str:
    """A summary job is owned by the configured executor of this workflow."""
    from management_portal.tools.application_targets import summary_resident, ApplicationUnconfigured
    try:
        executor = summary_resident()
    except (KeyError, ApplicationUnconfigured) as exc:
        raise InstructionError("instruction.not_found", str(exc)) from exc
    if executor != inv.caller:
        raise InstructionError("instruction.forbidden", "Only the configured summary executor can claim and submit jobs")
    return inv.caller


def _writer_identity(resident_id: str) -> tuple[str, str]:
    """``<resident>:<provider>:<model>:<effort>`` and account of the Resident writing summaries."""

    from management_portal.society_service.resident import backend as resident_backend
    from management_portal.society_service.resident import runtime_domain as resident_runtime_domain

    record = store().resident_record(resident_id)
    settings = resident_runtime_domain.read_resident_runtime_settings(record)
    provider = resident_backend.execution_provider(record)
    try:
        account = str(resident_backend.execution_account(record).get("account_id") or "")
    except Exception:  # noqa: BLE001 - an unresolved account is recorded as unknown
        LOGGER.warning("Execution account of Resident %s unresolved; recorded as unknown", resident_id, exc_info=True)
        account = ""
    model = str(settings.get("model") or "")
    effort = str(settings.get("reasoning_effort") or "")
    return f"{resident_id}:{provider}:{model}:{effort}", account


def claim_resident_summary_jobs(inv: Invocation) -> dict[str, Any]:
    holder = _summary_writer(inv)
    limit = inv.argument("limit")
    try:
        if claims := inv.argument("renew_claim_ids"):
            return _discovery().renew_summary_claims(holder, claims)
        return _discovery().claim_summary_jobs(holder, limit=int(limit) if limit else None)
    except Exception as exc:  # noqa: BLE001
        raise _summary_service_error(exc) from exc



def submit_resident_summary(inv: Invocation) -> dict[str, Any]:
    holder = _summary_writer(inv)
    model_version, account_id = _writer_identity(holder)
    try:
        return _discovery().submit_summary(
            holder, str(inv.argument("claim_id") or ""), inv.argument("summary"),
            model_version=model_version, account_id=account_id,
        )
    except Exception as exc:  # noqa: BLE001
        raise _summary_service_error(exc) from exc


def release_resident_summary_job(inv: Invocation) -> dict[str, Any]:
    holder = _summary_writer(inv)
    try:
        return _discovery().release_summary_job(
            holder, str(inv.argument("claim_id") or ""), str(inv.argument("reason") or ""),
        )
    except Exception as exc:  # noqa: BLE001
        raise _summary_service_error(exc) from exc








def _prompt_injection_view(settings: dict[str, Any], backend: str) -> dict[str, Any]:
    from management_portal.execution.prompt import prompt_injection
    if not backend:
        return {"state": "unavailable"}
    return prompt_injection.describe(settings.get("prompt_injection"), provider=backend)


def get_resident_text_input_snapshot(inv: Invocation) -> dict[str, Any]:
    from ..resident.execution_domain import text_only_input_snapshot
    text = inv.argument('text')
    if not isinstance(text, str) or not text.strip() or len(text.encode()) > 16000:
        raise invalid('Explicit text of at most 16000 UTF-8 bytes required')
    return text_only_input_snapshot(inv.argument('resident_id'), inv.caller, text=text)


def _runtime_settings_result(result: dict[str, Any], actor: str) -> dict[str, Any]:
    settings = result["runtime_settings"]
    revision = result.get("settings_revision", "")
    from management_portal.execution.resident.tool_settings_projection import desired_capability_config, tool_settings_projection
    metadata = {"always_provided_tools": [], "missing_tool_refs": []}
    application = dict(result.get("application") or {})
    if result.get("runtime_settings_resident_id"):
        settings = {**settings, "capability_config": desired_capability_config(settings)}
        metadata = tool_settings_projection(settings)
        selected = {item["ref"] for item in settings["capability_config"]["tools"] if item["enabled"]}
        if selected:
            from management_portal.execution.transport import ExecutionResponseUnknown, ExecutionServiceUnavailable
            try:
                rows = execution_client.service().tool_observations(result["runtime_settings_resident_id"], actor=actor)
            except (ExecutionResponseUnknown, ExecutionServiceUnavailable, PermissionError):
                rows = []
            application["observations"] = [row for row in rows if row["ref"] in selected]
    return {**metadata, "settings": settings, "prompt_injection": _prompt_injection_view(settings, result.get("backend", "")),
            "runtime_settings_resident_id": result["runtime_settings_resident_id"],
            "runtime_settings_revision": revision,
            "settings_revision": revision,
            "application": application,
            "quota_switch": result.get("quota_switch", {}),
            "runtime_settings_access": result.get("runtime_settings_access", "available")}


def get_resident_settings(inv: Invocation) -> dict[str, Any]:
    result = protocol().get_resident_runtime_settings(inv.argument("resident_id"), inv.caller)
    extra = {}
    if inv.argument("include_model_history") and result.get("runtime_settings_resident_id") and result.get("runtime_settings_access", "available") == "available":
        from ..resident.model_history import history
        extra["model_history"] = history(result["runtime_settings_resident_id"])
    return {**_runtime_settings_result(result, inv.caller), **extra, "reporting": result["reporting"],
            "reporting_effective": result["reporting_effective"],
            "reporting_revision": result["reporting_revision"]}


def update_resident_reporting(inv: Invocation) -> dict[str, Any]:
    from ..resident import reporting as resident_reporting

    return resident_reporting.update(inv.argument("resident_id"), inv.caller, inv.argument("reporting"),
                                     expected_revision=inv.argument("expected_revision"))


def _prompt_injection_change(resident_id: str, caller: str, change: Any) -> dict[str, Any]:
    """The stored prompt injection after a change made on the given preset or the current choices."""
    from management_portal.execution.prompt import prompt_injection

    if not isinstance(change, dict):
        raise invalid("changes.prompt_injection 必须是对象")
    unknown = sorted(set(change) - {"preset", "parts"})
    if unknown:
        raise invalid("changes.prompt_injection 不接受字段：" + "、".join(unknown), unknown_fields=unknown)
    from ..resident import execution_domain as execution
    from ..resident import record_domain as records

    with records.state_lock(resident_id):
        record = records.resolve_resident_runtime_target(resident_id, caller, require_visible=True).record
        execution.require_runtime_settings_target(record)
        current = execution.read_resident_runtime_settings(resident_id, caller)["runtime_settings"]
    try:
        return prompt_injection.apply_changes(
            current.get("prompt_injection"), preset=str(change.get("preset") or ""), parts=change.get("parts"),
        )
    except ValueError as exc:
        raise invalid(str(exc)) from exc


def update_resident_settings(inv: Invocation) -> dict[str, Any]:
    resident_id = inv.argument("resident_id")
    changes = dict(inv.argument("changes") or {})
    unknown = sorted(set(changes) - SETTINGS_FIELDS.keys() - {"restore_model_from_cursor"})
    if unknown:
        raise invalid("changes 不接受字段：" + "、".join(unknown), unknown_fields=unknown)
    if not changes:
        raise invalid("changes 不能为空")
    if "prompt_injection" in changes:
        changes["prompt_injection"] = _prompt_injection_change(resident_id, inv.caller, changes["prompt_injection"])
    payload = {"runtime_settings": changes}
    if inv.argument("expected_revision") is not None:
        payload["expected_revision"] = inv.argument("expected_revision")
    result = protocol().update_resident_runtime_settings(resident_id, inv.caller, payload)
    return {**_runtime_settings_result({**result, "runtime_settings_resident_id": resident_id}, inv.caller),
            "next_turn_fields": list(result["next_turn_fields"])}


def _readable_settings(inv: Invocation) -> tuple[str, dict[str, Any]]:
    resident_id = inv.argument("resident_id")
    if _family_role(resident_id) == "facade":
        resident_id = _facade_router(resident_id)
    result = protocol().get_resident_runtime_settings(resident_id, inv.caller)
    settings = result["runtime_settings"]
    return resident_id, dict(settings)


def preview_prompt_injection(inv: Invocation) -> dict[str, Any]:
    from management_portal.society_service.resident import prompt_domain as resident_prompt_domain
    from management_portal.society_service.resident import record_domain as resident_record_domain

    # Reading the settings checks that the caller may see this Resident's configuration.
    resident_id, _settings = _readable_settings(inv)
    record = resident_record_domain.find_resident(resident_id)
    if not record:
        raise invalid(f"Resident 不存在：{resident_id}")
    try:
        return resident_prompt_domain.preview_prompt_injection(
            record, inv.caller, str(inv.argument("turn") or "first"),
        )
    except ValueError as exc:
        raise invalid(str(exc)) from exc


def restart_session(inv: Invocation) -> dict[str, Any]:
    from management_portal.society_service.resident import domain as resident_domain

    resident_id = inv.argument("resident_id")
    body: dict[str, Any] = {}
    if inv.argument("provider"):
        body["target_provider"] = inv.argument("provider")
    if inv.argument("account_id"):
        body["target_account"] = inv.argument("account_id")
    for name in ("model", "reasoning_effort"):
        if inv.argument(name):
            body[name] = inv.argument(name)
    for name in ("prompt_context", "backend_options", "collaboration_mode", "service_tier", "permission_preset", "account_selection"):
        if inv.argument(name) is not None:
            body[name] = inv.argument(name)
    if inv.argument("auto_recover_account") is True:
        if body:
            raise ValueError("自动迁移不能同时指定目标账号或运行设置")
        body["auto_recover_account"] = True
    if inv.argument("retiring_account_id"):
        if not body.get("auto_recover_account"):
            raise ValueError("删除前迁移必须使用自动选号")
        body["retiring_account_id"] = inv.argument("retiring_account_id")
    if {"target_provider", "target_account", "account_selection", "auto_recover_account"} & body.keys():
        body["operation"] = "switch_account"
    if inv.idempotency_key:
        body["idempotency_key"] = inv.idempotency_key
    # A new restart supersedes an unfinished one inside restart_resident_session
    # (decision_d19b9909a674); a conflict raised there is another caller's restart.
    result = resident_domain.restart_resident_session(resident_id, inv.caller, body)
    return {
        **result,
        "restart_id": str(result.get("restart_id") or ""),
        "status": str(result.get("status") or ""),
    }


def get_session_restart(inv: Invocation) -> dict[str, Any]:
    from management_portal.society_service.resident import domain as resident_domain

    result = resident_domain.get_resident_session_restart(inv.argument("resident_id"), inv.caller)
    restart = result.get("restart") or {}
    return {
        **result,
        "restart_id": str(restart.get("restart_id") or ""),
        "status": str(restart.get("status") or "none"),
        "source_session": restart.get("source") or result.get("source") or {},
        "target_session": restart.get("target") or {},
        "operation_id": restart.get("operation_id") or restart.get("restart_id", ""),
        "operation": restart.get("operation", "restart"),
        "phase": restart.get("phase", ""),
        "context_result": restart.get("context_result", ""),
        **({"cleanup_pending": restart["cleanup_pending"]} if "cleanup_pending" in restart else {}),
        "actual_binding": result.get("actual_binding") or {},
    }


def cancel_session_restart(inv: Invocation) -> dict[str, Any]:
    from management_portal.society_service.resident import domain as resident_domain

    result = resident_domain.cancel_resident_session_restart(
        inv.argument("resident_id"), inv.caller, inv.argument("restart_id"),
    )
    return {
        **result,
        "restart_id": str(result.get("restart_id") or inv.argument("restart_id")),
        "status": str(result.get("status") or ""),
    }


def bind_workspace(inv: Invocation) -> dict[str, Any]:
    resident_id = inv.argument("resident_id")
    lineage_id = lineage_of_resident(resident_id)
    payload = {"resident_id": resident_id, "path": inv.argument("path")}
    if inv.argument("purpose"):
        payload["purpose"] = inv.argument("purpose")
    result = lineage_resident_workspaces().bind_node_workspace(lineage_id, payload, inv.caller)
    roots = (result.get("workspace") or {}).get("workspaces") or []
    from pathlib import Path

    path = str(Path(inv.argument("path")).resolve())
    binding = next((root for root in roots if root.get("path") == path), None)
    if binding is None:
        raise RuntimeError("绑定完成后无法读取工作区根")
    pending = result.get("mount") or {}
    return {"binding": binding, **{key: pending[key] for key in
            ("workspace_document_pending", "operation_id") if key in pending}}


def unbind_workspace(inv: Invocation) -> dict[str, Any]:
    resident_id = inv.argument("resident_id")
    lineage_id = lineage_of_resident(resident_id)
    payload = {"resident_id": resident_id, "workspace_id": inv.argument("workspace_id")}
    result = lineage_resident_workspaces().unbind_node_workspace(lineage_id, payload, inv.caller)
    workspaces = lineage_resident_workspaces().get_node_workspaces(lineage_id, resident_id, inv.caller)
    bindings = workspaces.get("workspaces") if isinstance(workspaces, dict) else workspaces
    pending = result.get("workspace_binding") or {}
    return {"bindings": bindings or [], **{key: pending[key] for key in
            ("workspace_document_pending", "operation_id") if key in pending}}


def update_resident_work_summary(inv: Invocation) -> dict[str, Any]:
    from ..resident_context import work_summary
    return work_summary.update_resident_work_summary(
        inv.caller, str(inv.argument("resident_id")),
        summary=inv.argument("summary"), message_ids=inv.argument("message_ids"),
    )


def update_resident_summary_consolidation(inv: Invocation) -> dict[str, Any]:
    from ..resident_context import work_summary
    return work_summary.update_resident_summary_consolidation(
        inv.caller, inv.argument("resident_id"), inv.argument("consolidation"),
    )


def update_facade_summary(inv: Invocation) -> dict[str, Any]:
    from ..resident_context import work_summary
    return work_summary.update_facade_summary(
        inv.caller, inv.argument("resident_id"), inv.argument("summary"), inv.argument("source_versions"),
    )


def get_facade_summary_inputs(inv: Invocation) -> dict[str, Any]:
    from ..resident_context import work_summary
    return work_summary.get_facade_summary_inputs(
        inv.caller, inv.argument("resident_id"), overview_only=bool(inv.argument("overview_only")),
    )


def list_agent_context_options(inv: Invocation) -> dict[str, Any]:
    from ..shared.agent_context_selection import list_options

    return list_options()


HANDLERS = {
    "ListAgentContextOptions": list_agent_context_options,
    'GetResidentTextInputSnapshot': get_resident_text_input_snapshot,
    "UpdateResidentWorkSummary": update_resident_work_summary,
    "UpdateResidentSummaryConsolidation": update_resident_summary_consolidation,
    "UpdateFacadeSummary": update_facade_summary,
    "GetFacadeSummaryStatus": get_facade_summary_inputs,
    "GetFacadeSummaryInputs": get_facade_summary_inputs,
    "CreateResident": create_resident,
    "ForkResident": fork_resident,
    "PromoteSeed": promote_seed,
    "GetResident": get_resident,
    "GetResidentInitialization": get_resident_initialization,
    "RetryResidentInitialization": retry_resident_initialization,
    "SearchResidents": search_residents,
    "UpdateResident": update_resident,
    "GetResidentSummaries": get_resident_summaries,
    "RequestResidentSummaryRebuild": request_resident_summary_rebuild,
    "GetResidentSummaryQueue": get_resident_summary_queue,
    "ClaimResidentSummaryJobs": claim_resident_summary_jobs,
    "SubmitResidentSummary": submit_resident_summary,
    "ReleaseResidentSummaryJob": release_resident_summary_job,
    "GetResidentSettings": get_resident_settings,
    "UpdateResidentSettings": update_resident_settings,
    "UpdateResidentReporting": update_resident_reporting,
    "GetPromptInjectionPreview": preview_prompt_injection,
    "RestartSession": restart_session,
    "GetSessionRestart": get_session_restart,
    "CancelSessionRestart": cancel_session_restart,
    "BindWorkspace": bind_workspace,
    "UnbindWorkspace": unbind_workspace,
}
