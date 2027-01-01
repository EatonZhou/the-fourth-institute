"""Resident domain responsibilities: record."""
from __future__ import annotations

import json
import os

from ...identity import resource_ids as identity_contract; from .. import invariant_locks; from . import backend as resident_backend, catalog as resident_catalog, execution_work as resident_execution_work, lineage as resident_lineage, state as resident_state, storage as resident_storage
from pathlib import Path
from typing import Any, Mapping
import copy
from management_portal.execution import slash_commands
from management_common.actor_identity import canonical_actor_id
import re
from contextlib import contextmanager

from . import domain_common as resident_domain_common
from ..domain_ports import resident_domain_port, resident_lineage_host_port
from .access import actor_can_manage_residents, resident_deliverable_to_actor as _resident_deliverable_to_actor, resident_visible_to_actor as _resident_visible_to_actor
from .lifecycle import ResidentLifecycleOperations


def _new_workspace_id(existing_ids: set[str] | None = None) -> str:
    occupied = {str(value or "").strip() for value in existing_ids or set()}
    return identity_contract.creation_candidate_id("workspace", occupied)

REF_ITEM_CHAR_LIMIT = int(os.getenv("RESIDENT_AGENT_REF_ITEM_CHAR_LIMIT", "30000"))

REF_TOTAL_CHAR_LIMIT = int(os.getenv("RESIDENT_AGENT_REF_TOTAL_CHAR_LIMIT", "80000"))


_BACKEND_SESSION_STATES = frozenset({
    "active",
    "creating",
    "deleted",
    "failed",
    "pending_create",
})


def _backend_session_state(
    stored_state: object,
    *,
    backend_session_id: object,
) -> str:
    """Return backend-session lifecycle state independent of Resident work state."""

    state = str(stored_state or "").strip().lower()
    if state in _BACKEND_SESSION_STATES:
        return state
    return "active" if str(backend_session_id or "").strip() else "pending_create"


def record_backend_session_state(
    record: Mapping[str, object],
    *,
    provider_binding: Mapping[str, object] | None = None,
) -> str:
    """Project session state without permitting Scheduler lifecycle values."""

    backend_session_id = (
        resident_backend.record_session_id(record)
        if provider_binding is None
        else resident_backend.session_id(
            provider_binding.get("backend_session_id")
        )
    )
    return _backend_session_state(
        record.get("session_state"),
        backend_session_id=backend_session_id,
    )


def apply_resident_resource_identity(record: dict[str, Any]) -> None:
    resident_id = str(record.get("resident_id") or "").strip()
    if resident_id:
        identity_contract.validate_id(resident_id, "resident")
    else:
        resident_id = resident_domain_common.new_resident_id()
        record["resident_id"] = resident_id
    lineage_id = str(record.get("lineage_id") or "").strip()
    if lineage_id:
        identity_contract.validate_id(lineage_id, "lineage")
    else:
        lineage_id = resident_domain_common.new_lineage_id()
        record["lineage_id"] = lineage_id


def resident_resource_identity_signature(record: dict[str, Any]) -> dict[str, Any]:
    """Return only fields projected to ResourceService, excluding runtime state."""
    bindings = sorted(
        (
            str(item.get("workspace_id") or "").strip(),
            str(item.get("path") or "").strip(),
        )
        for item in record.get("workspace_bindings") or []
        if isinstance(item, dict)
        and (
            str(item.get("workspace_id") or "").strip()
            or str(item.get("path") or "").strip()
        )
    )
    return {
        "resident_id": str(record.get("resident_id") or "").strip(),
        "lineage_id": str(record.get("lineage_id") or "").strip(),
        "title": str(record.get("title") or ""),
        "description": str(record.get("description") or ""),
        "project_id": str(record.get("project_id") or "").strip(),
        "principal_hierarchy": copy.deepcopy(record.get("principal_hierarchy")),
        "personal_owner_id": str(record.get("personal_owner_id") or "").strip(),
        "backend": str(record.get("backend") or "codex").strip(),
        "owned_workspace_id": str(record.get("owned_workspace_id") or "").strip(),
        "workspace_bindings": bindings,
        "created_at": str(record.get("created_at") or "").strip(),
    }


def canonical_derived_resident_record(
    anchor: dict[str, Any],
    resident: dict[str, Any],
) -> dict[str, Any]:
    """Build one complete Resident created by a derivation operation."""

    payload = dict(resident)
    if (payload.get("principal_hierarchy") or {}).get("level") in {"project", "lineage"}:
        payload.pop("principal_hierarchy", None)

    for field in (
        "personal_owner_id",
        "project_id",
        "backend",
        "lineage_title",
        "lineage_project_id",
        "workspace_root",
        "workspace_path",
        "workspace_paths",
    ):
        if field not in payload and field in anchor:
            payload[field] = copy.deepcopy(anchor[field])
    payload.update({
        "schema": resident_storage.RESIDENT_RECORD_SCHEMA,
        "resident_id": resident_lineage.resident_id(resident),
        "lineage_id": resident_lineage.lineage_id(anchor),
        "folder_schema": resident_domain_common.LINEAGE_FOLDER_SCHEMA_VERSION,
        "title": str(resident.get("title") or resident_lineage.resident_id(resident)),
        "session_state": record_backend_session_state(resident),
        # A derived Resident is usable at once; only registration waits for its resources.
        "registration_state": "ready",
    })
    return payload


def sync_lineage_member_credentials(
    lineage: dict[str, Any],
    *,
    previous_lineage: dict[str, Any] | None = None,
) -> None:
    """Project Lineage membership to Resident credentials."""

    lineage_id = str(lineage.get("lineage_id") or "").strip()
    if not identity_contract.is_valid_id(lineage_id, "lineage"):
        raise ValueError("formal member projection requires a canonical lineage_id")
    resident_ids = list(dict.fromkeys(
        str(node.get("id") or "").strip()
        for node in lineage.get("nodes") or []
        if isinstance(node, dict)
        and identity_contract.is_valid_id(
            str(node.get("id") or "").strip(),
            "resident",
        )
    ))
    previous_resident_ids = {
        str(node.get("id") or "").strip()
        for node in (previous_lineage or {}).get("nodes") or []
        if isinstance(node, dict)
        and identity_contract.is_valid_id(
            str(node.get("id") or "").strip(),
            "resident",
        )
    }
    added_resident_ids = set(resident_ids).difference(previous_resident_ids)
    removed_resident_ids = previous_resident_ids.difference(resident_ids)
    resident_ids_to_read = added_resident_ids | removed_resident_ids
    if not resident_ids_to_read:
        return
    records = {
        str(item.get("resident_id") or "").strip(): item
        for item in resident_catalog.get_catalog().get_many(
            sorted(resident_ids_to_read)
        )
        if isinstance(item, dict)
    }
    from . import hatg_credentials as resident_hatg_credentials

    for resident_id in sorted(added_resident_ids):
        record = records.get(resident_id)
        # New-Lineage registration persists the graph before its first
        # Resident fact. _save_resident_record() completes this same projection
        # immediately afterwards once the catalog entry exists.
        if record is None:
            continue
        if str(record.get("lineage_id") or "").strip() != lineage_id:
            if (lineage.get("principal_hierarchy") or {}).get("level") == "project":
                # Structural participation does not change the execution credential's home.
                continue
            raise ValueError(
                f"HATG Resident belongs to another Lineage: {resident_id}"
            )
        resident_hatg_credentials.ensure_resident_credential(
            resident_id,
            lineage_id,
        )


def resident_folder_path(record: dict[str, Any]) -> Path:
    workspace = resident_workspace_path(record)
    resident_id = resident_domain_common.record_resident_id(record)
    if not resident_id:
        raise ValueError("resident_id missing")
    return workspace / "residents" / resident_id


def resident_owned_workspace_path(
    record: dict[str, Any],
    resident_id: str = "",
) -> Path:
    return resident_catalog.owned_workspace_path(record, resident_id)


def set_resident_owned_workspace_binding(record: dict[str, Any], *, resident_id: str = "") -> dict[str, Any]:
    """Prepare one owned Workspace and only explicit additional relationships."""
    from .workspace_storage import apply_binding_projection, canonical_path
    if record.get("deleted_at"):
        raise KeyError("resident not found")
    target_id = resident_id or resident_domain_common.record_resident_id(record)
    path = canonical_path(resident_owned_workspace_path(record, target_id))
    previous = record.get("owned_workspace") or {}
    # A Fork owns a new Workspace, while a move preserves the original ID.
    own_id = (record.get("owned_workspace_id") if target_id == resident_domain_common.record_resident_id(record) else "")
    if previous.get("path") and Path(previous["path"]).parent.name != target_id:
        own_id = ""
    own_id = own_id or _new_workspace_id()
    bindings = [copy.deepcopy(item) for item in record.get("workspace_bindings") or []
                if item["workspace_id"] != own_id and canonical_path(item["path"]) != path]
    record.update(owned_workspace_id=own_id,
                  owned_workspace={"workspace_id": own_id, "path": path},
                  workspace_bindings=bindings)
    apply_binding_projection(record)
    return record


def require_resident_owned_workspace_binding(
    record: dict[str, Any],
) -> dict[str, Any]:
    """Return the canonical private Workspace Binding without changing it."""

    if record.get("deleted_at"):
        raise KeyError("resident not found")
    if not resident_catalog.default_cwd_path(record):
        raise ValueError(
            "Resident default Workspace Binding does not match current contract"
        )
    return dict(record["owned_workspace"])


def validated_resident_record_payload(
    record: dict[str, Any],
) -> dict[str, Any]:
    payload = copy.deepcopy(dict(record))
    payload.pop("intake_state", None)
    payload["schema"] = resident_storage.RESIDENT_RECORD_SCHEMA
    resident_catalog.get_catalog().validate_record(payload)
    return payload


def resident_instructions_path(record: dict[str, Any]) -> Path:
    return resident_folder_path(record) / resident_domain_common.RESIDENT_INSTRUCTIONS_FILE


def sessions_path(record: dict[str, Any]) -> Path:
    return resident_folder_path(record) / "runtime"


def session_token_usage_payload(record: dict[str, Any]) -> dict[str, Any]:
    usage = resident_domain_common.clean_token_usage(record.get("last_turn_usage"))
    return {
        "summary": {
            "last_turn_usage": usage,
            "updated_at": str(record.get("last_turn_usage_at") or ""),
        }
    }


def resident_goal_payload(
    record: dict[str, Any],
    *,
    job: dict[str, Any] | None = None,
    last_user_message: str = "",
) -> dict[str, Any]:
    active_job = job if isinstance(job, dict) else {}
    current_job = str(active_job.get("raw_message") or active_job.get("effective_message") or active_job.get("message") or "").strip()
    goal_command = slash_commands.parse_goal_command(current_job)
    job_outcome = resident_execution_work.outcome(active_job)
    if goal_command and (
        resident_execution_work.is_active(active_job)
        or job_outcome in {"cancelled"}
    ):
        action = str(goal_command.get("action") or "")
        if action in {"set", "resume", "observe"}:
            return {
                **(
                    {"objective": str(goal_command.get("objective") or "")}
                    if goal_command.get("objective")
                    else {}
                ),
                "status": (
                    "active"
                    if resident_execution_work.is_active(active_job)
                    else "paused"
                ),
            }
    return {
        "resident_id": str(record.get("resident_id") or ""),
        "title": str(record.get("title") or record.get("resident_id") or ""),
        "state": record_backend_session_state(record),
        "current_job": "" if current_job.startswith("/") else current_job,
        "last_user_message": str(last_user_message or ""),
    }


def _runtime_error_code(message: str) -> str:
    from management_portal.execution.providers.failures import is_outcome_unknown, is_usage_limit_failure

    text = str(message or "").casefold()
    if text.splitlines()[:1] == ["deadlock detected"]:
        return "database_deadlock"
    if text.startswith("codex history exceeds the import budget ("):
        return "history_import_budget"
    if is_outcome_unknown(message):
        return "provider_outcome_unknown"
    # Persisted failures may predate structured transport codes. Only the
    # local service's own diagnostic prefix identifies these old records;
    # a bare connection reset still does not prove a planned handover.
    if text.startswith("executionservice "):
        return "execution_rpc"
    if is_usage_limit_failure(message):
        return "provider_usage_limit"
    if (
        "failed to load configuration" in text
        or "failed to parse configuration" in text
        or "failed to read configuration" in text
    ):
        return "configuration"
    if "refresh token" in text or "token_invalidated" in text or "access token" in text:
        return "auth"
    if "rate limit" in text or "429" in text:
        return "rate_limit"
    if "canceling statement due to lock timeout" in text:
        return "database_lock_timeout"
    if "timed out" in text or "timeout" in text:
        return "timeout"
    if "permission" in text or "sandbox" in text or "operation not permitted" in text:
        return "permission"
    if "network" in text or "connection" in text or "dns" in text:
        return "network"
    return "unknown"


def _model_lookup_notice(raw: str) -> str:
    # The provider may deliberately give the same response for a missing
    # model and a model outside the API account's entitlements.
    response = re.fullmatch(r"([\w.-]+) returned HTTP (400|404):\s*(.+)", raw, re.S)
    if not response:
        return ""
    provider, status, body = response.groups()
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return ""
    error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error, dict):
        return ""
    model = re.fullmatch(
        r"Not found the model ([\w./:-]{1,120}) or Permission denied\.?",
        str(error.get("message") or ""), re.I,
    )
    if not model and error.get("code") != "model_not_found":
        return ""
    name = f" {model[1]}" if model else ""
    return f"模型服务 {provider} 返回 HTTP {status}，找不到模型{name}，或当前 API 账号无权使用该模型。"


def _antigravity_request_notice(raw, details):
    from management_portal.execution.providers.antigravity.history import BAD_REQUEST_MESSAGE

    if raw != BAD_REQUEST_MESSAGE:
        return ""
    if isinstance(details, dict) and details.get("tools_started"):
        return "Antigravity 拒绝了后续模型请求（HTTP 400）。本轮已调用工具，请核对已完成的操作，只继续未完成的部分。"
    return "Antigravity 拒绝了模型请求（HTTP 400）。请检查输入，核对执行进度后再继续。"


def _codex_read_timeout(message: str) -> str:
    if message == "Codex app-server model/list timed out":
        return "Codex 获取模型列表超时，请稍后重试"
    if message == "Codex app-server thread/resume timed out":
        return "Codex 恢复会话超时，请稍后重试"
    if re.fullmatch(
        r"Codex app-server request failed: failed to read thread: thread-store internal error: "
        r"failed to read thread metadata for \S+: pool timed out while waiting for an open connection",
        message,
    ):
        return "Codex 读取会话信息超时，请稍后重试"
    return ""


def runtime_error_payload(
    raw_error: str,
    *,
    code: str = "",
    details: dict[str, Any] | None = None,
    continuation_exhausted: bool = False,
) -> dict[str, Any]:
    raw = str(raw_error or "").strip()
    if not raw:
        return {}
    from management_portal.execution.providers.failures import is_outcome_unknown, is_usage_limit_failure

    supplied_code = str(code or "").strip().lower()
    if is_outcome_unknown(raw):
        supplied_code = "provider_outcome_unknown"
    if is_usage_limit_failure(raw, code=supplied_code):
        supplied_code = "provider_usage_limit"
    notice = _antigravity_request_notice(raw, details)
    if notice:
        supplied_code = "provider_bad_request"
    elif notice := _model_lookup_notice(raw):
        supplied_code = "provider_model_unavailable"
    payload = {
        "message": notice or _codex_read_timeout(raw) or resident_domain_common.truncate_text(raw, 1600),
        "code": supplied_code or _runtime_error_code(raw),
        "source": "execution_result",
        "raw_error": resident_domain_common.truncate_text(raw, 1600),
    }
    if continuation_exhausted:
        payload["continuation_exhausted"] = True
        payload["message"] = "自动续做一次后仍失败，已停止自动恢复。" + (
            notice or "请核对已有操作后手动处理。" + payload["message"]
        )
    if isinstance(details, dict) and details:
        payload["details"] = dict(details)
    return payload


def runtime_failure_summary(
    raw_error: str,
    runtime_error: dict[str, Any] | None = None,
) -> str:
    details = runtime_error if isinstance(runtime_error, dict) else {}
    message = str(details.get("message") or raw_error or "").strip()
    if details.get("continuation_exhausted"):
        return message
    folded = message.casefold()
    code = str(details.get("code") or _runtime_error_code(message)).strip().lower()
    from management_portal.execution.providers.failures import is_outcome_unknown

    if code in {"unknown", "network", "timeout"}:
        inferred = _runtime_error_code(message)
        if inferred in {"database_deadlock", "history_import_budget"}:
            code = inferred
    if is_outcome_unknown(message):
        code = "provider_outcome_unknown"
    if code in {"network", "timeout", "unknown"} and folded.startswith("executionservice "):
        code = "execution_rpc"
    from management_portal.execution.providers.codex_app_server_protocol import closing_thread_id

    if code == "provider_thread_closing" or closing_thread_id(message):
        return "Codex 会话关闭尚未完成，请稍后重试"
    if summary := _antigravity_request_notice(str(details.get("raw_error") or message), details.get("details")):
        return summary
    if summary := _model_lookup_notice(str(details.get("raw_error") or message)):
        return summary
    if summary := _codex_read_timeout(str(details.get("raw_error") or message)):
        return summary
    if "app-server" in folded and any(
        marker in folded
        for marker in ("connection", "closed", "disconnected", "lost", "unavailable")
    ):
        return "Codex app-server 连接中断"
    if "execution ended with status cancelled" in folded or "execution was cancelled" in folded:
        return "执行已取消"
    if "stopped by" in folded or "execution stopped" in folded:
        return "执行被停止"
    summaries = {
        "auth": "模型服务认证失败",
        "configuration": "Codex 配置加载失败",
        "rate_limit": "模型服务达到速率限制",
        "timeout": "执行超时",
        "database_deadlock": "数据库事务发生死锁",
        "history_import_budget": "导入的历史超过 Codex 上下文预算，请缩短历史或使用新会话",
        "database_lock_timeout": "数据库锁等待超时",
        "permission": "执行权限不足",
        "network": "模型后端连接中断",
        "execution_rpc": "本地执行服务通信中断，执行状态待确认",
        "execution_rpc_unavailable": "本地执行服务暂不可用",
        "execution_rpc_response_unknown": "本地执行服务响应丢失，执行状态待确认",
        "provider_turn_interrupted": "模型后端中断了本轮执行",
        "provider_outcome_unknown": "模型执行结果不确定，未自动重试",
        "provider_usage_limit": "本次尝试因模型账号额度不足而中断",
    }
    if code in summaries:
        return summaries[code]
    compact = re.sub(r"\s+", " ", message).strip()
    return resident_domain_common.truncate_text(compact or "执行意外结束", 240)


def resident_quota_override(record: Mapping[str, Any]) -> dict[str, Any]:
    policy = record.get("quota_reserve_override")
    if not isinstance(policy, dict) or policy.get("binding_id") != resident_backend.execution_binding_id(record):
        return {}
    return copy.deepcopy(policy)


def clear_threshold_release(record):
    """Keep a newer disabled revision so stale saves cannot restore a release."""
    policy = resident_quota_override(record)
    if policy.get("enabled") and not policy.get("credits_scope"):
        record["quota_reserve_override"] = {
            "binding_id": policy["binding_id"], "enabled": False, "revision": policy["revision"] + 1,
        }
        return True
    return False


@contextmanager
def state_lock(resident_id: object, *, transactional=True):
    """Protect short state transitions of exactly one Resident."""

    with invariant_locks.resident_lock(resident_id, transactional=transactional):
        yield


def lifecycle_operations() -> ResidentLifecycleOperations:
    return ResidentLifecycleOperations(resident_catalog.get_catalog().state_store)


def run_lifecycle_operation(operation_id: str) -> str:
    """Run one journaled lifecycle operation with the step table the Resident domain host serves."""
    return lifecycle_operations().run(operation_id, resident_domain_port.apply_resident_lifecycle_step)


def resident_registration_projection_receipt(
    record: dict[str, Any], *, committed_revision: int | None = None,
) -> dict[str, Any]:
    store = resident_catalog.get_catalog().state_store
    if committed_revision is None:
        committed_revision = int(store.lineage_definition(record["lineage_id"])["revision"])
    return {
        "projection": "resident.resource_bundle",
        "resident_id": record["resident_id"],
        "lineage_id": record["lineage_id"],
        "committed_revision": committed_revision,
    }


def require_resident_registration_ready(record: dict[str, Any]) -> None:
    if not resident_catalog.registration_ready(record):
        from management_common.projection_receipts import CommittedProjectionError

        raise CommittedProjectionError([resident_registration_projection_receipt(record)])


def workspace_paths(record: dict) -> list[str]:
    return resident_domain_common.dedupe_strings([
        str(binding["path"])
        for binding in record.get("workspace_bindings") or []
    ])


def resident_workspace_roots(record: dict) -> list[dict[str, Any]]:
    from management_portal.resources import get_resource_service

    bindings = [record["owned_workspace"], *record.get("workspace_bindings", [])]
    # Names belong to WorkspaceStore, never to the Resident's saved bindings.
    # One current batch also works when the caller retained an older Resident
    # record; no cross-request cache needs invalidation after a rename.
    rows = get_resource_service().workspace_rows([binding["workspace_id"] for binding in bindings]) if bindings else {}
    roots = []
    for binding in bindings:
        workspace_id = binding["workspace_id"]
        # During initial registration the owned Workspace may not exist yet.
        title = rows.get(workspace_id, {}).get("title") or Path(binding["path"]).name
        roots.append({"workspace_id": workspace_id, "directory_id": workspace_id, "path": binding["path"],
                      "title": title, "label": title,
                      "purpose": binding.get("purpose", ""),
                      "is_primary": workspace_id == record["owned_workspace_id"]})
    return roots


def resident_default_cwd_path(record: dict) -> str:
    return resident_catalog.default_cwd_path(record)


def resident_workspace_roots_with_usage(record: dict) -> tuple[list[dict[str, Any]], str]:
    roots = resident_workspace_roots(record)
    default_cwd = resident_default_cwd_path(record)
    annotated = [
        {
            **root,
            "is_primary": bool(
                default_cwd
                and root.get("workspace_id") == record["owned_workspace_id"]
            ),
        }
        for root in roots
    ]
    return annotated, default_cwd


def find_resident(resident_id: str) -> dict | None:
    record = resident_lineage.find(resident_id)
    return record


def find_resident_for_admission(resident_id: str) -> dict | None:
    try:
        return resident_catalog.get_catalog().get_admission(resident_id)
    except KeyError:
        return None


def require_visible_record(record: dict[str, Any], actor: str, *, delivery: bool = False) -> None:
    """Authorize the exact live row, whether loaded separately or in a batch."""
    actor_id = canonical_actor_id(actor)
    reaches = _resident_deliverable_to_actor if delivery else _resident_visible_to_actor
    if not reaches(record, actor_id):
        if not actor_can_manage_residents(actor_id):
            raise PermissionError("需要已登录的 User 或 Resident")
        # Keep a personal AMA unknown to anyone without access.
        raise KeyError("resident not found")
    require_resident_registration_ready(record)


def resolve_resident_admission_target(
    resident_id: str, actor: str = "", *, require_visible: bool = False, delivery: bool = False,
) -> resident_domain_common.ResidentRuntimeTarget:
    """The Resident an input is for; ``delivery`` asks only that the actor may deliver to it, not read it."""
    exact_id = str(resident_id or "").strip()
    record = find_resident_for_admission(exact_id)
    if not record:
        raise KeyError("resident not found")
    if require_visible:
        require_visible_record(record, actor, delivery=delivery)
    return resident_domain_common.ResidentRuntimeTarget(resident_id=exact_id, record=record)


def find_resident_canonical(resident_id: str) -> dict | None:
    """Read canonical Resident state without crossing into ResourceService."""

    try:
        record = resident_catalog.get_catalog().get(str(resident_id or "").strip())
    except KeyError:
        return None
    return record


def resolve_resident_runtime_target(
    resident_id: str,
    actor: str = "",
    *,
    require_visible: bool = False,
    delivery: bool = False,
) -> resident_domain_common.ResidentRuntimeTarget:
    """The Resident ``resident_id`` names; ``delivery`` asks only that the actor may deliver to it, not read it."""
    exact_id = str(resident_id or "").strip()
    exact = find_resident(exact_id)
    if not exact:
        raise KeyError("resident not found") from None
    if require_visible:
        require_visible_record(exact, actor, delivery=delivery)
    return resident_domain_common.ResidentRuntimeTarget(
        resident_id=exact_id,
        record=exact,
    )


def resolve_resident_resource_target(
    resident_id: str,
) -> resident_domain_common.ResidentRuntimeTarget:
    """Resolve canonical Resident state without entering ResourceService.

    ResourceService delegates Resident content reads to this domain.  The
    projection path therefore reads the canonical catalog directly and must
    not recurse back through ResourceService.
    """

    exact_id = str(resident_id or "").strip()
    catalog = resident_catalog.get_catalog()
    try:
        exact = catalog.get_historical(exact_id)
    except KeyError:
        raise KeyError("resident not found") from None
    return resident_domain_common.ResidentRuntimeTarget(
        resident_id=exact_id,
        record=exact,
    )


def save_resident_record(record: dict, *, commit_configuration: bool = False, commit_intake: bool = False,
                         agent_data_fork: dict | None = None) -> None:
    record.pop("folder_sync_error", None)
    resident_id = str(record.get("resident_id") or "").strip()
    if not resident_id:
        return
    catalog = resident_catalog.get_catalog()
    if "principal_hierarchy" not in record and record.get("lineage_id"):
        from .. import principal_hierarchy as hierarchy
        from ..lineage.metadata_storage import read_many
        homes = catalog.state_store.database.write(lambda c: read_many(c, [record["lineage_id"]]))
        if homes:
            home = homes[0]
            evidence = {"scope_ids": [home["project_id"]] if home.get("project_id") else []}
            if home.get("lineage_membership") == "personal":
                evidence["category"] = "personal_ama"
            elif (home.get(hierarchy.FIELD) or {}).get("level") == "user":
                evidence["category"] = "user_scope_member"
            record[hierarchy.FIELD] = hierarchy.classify_existing(record, home, evidence=evidence)
    resident_backend.validate_resident_session_identity(record)
    persisted = validated_resident_record_payload(record)
    try:
        previous = resident_catalog.get_catalog().get(resident_id)
    except KeyError:
        previous = {}
    identity_changed = (
        not isinstance(previous, dict)
        or not previous
        or resident_resource_identity_signature(previous)
        != resident_resource_identity_signature(record)
    )
    catalog = resident_catalog.get_catalog()

    def commit() -> None:
        try:
            current_policy = resident_quota_override(catalog.get(resident_id))
        except KeyError:
            current_policy = {}
        incoming_policy = resident_quota_override(persisted)
        if current_policy and int(current_policy["revision"]) >= int(incoming_policy.get("revision") or 0):
            persisted["quota_reserve_override"] = current_policy
            record["quota_reserve_override"] = copy.deepcopy(current_policy)
        record["registration_state"] = catalog.upsert(
            persisted, commit_configuration=commit_configuration, commit_intake=commit_intake,
        )
        if identity_changed:
            # The identity writer may have reconciled a pre-rename runtime
            # snapshot. Publish its committed fields, not that stale snapshot.
            committed = catalog.state_store.residents_by_id([resident_id])[0]
            if agent_data_fork is not None:
                committed["agent_data_fork"] = agent_data_fork
            catalog.state_store.enqueue_resident_resource_projection(
                resident_id,
                committed,
            )

    catalog.state_store.transaction(commit)
    if identity_changed:
        resident_lineage_host_port.invalidate_lineage_read_cache(
            str(record.get("lineage_id") or "")
        )
    from management_portal.society_service.changes import resident_changed

    if resident_catalog.registration_ready(record):
        resident_changed(
            resident_id,
            scope="identity" if identity_changed else "runtime",
        )
        if previous.get("session_restart") != persisted.get("session_restart"):
            resident_changed(resident_id, scope="session_restart")


def resident_workspace_path(record: dict) -> Path:
    raw = str(record.get("workspace_path") or "").strip()
    if not raw:
        raise ValueError("resident workspace_path missing")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ValueError("resident workspace_path must be absolute")
    return path.resolve(strict=False)


def resident_intake_state(record: Mapping[str, Any]) -> str:
    return resident_state.INTAKE_CLOSED if record.get("intake_open") is False else resident_state.INTAKE_OPEN
