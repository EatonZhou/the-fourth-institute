"""Resident domain responsibilities: fork."""
from __future__ import annotations

from . import domain_common as resident_domain_common, execution_provider as resident_execution_provider

from ...identity import resource_ids as identity_contract; from . import backend as resident_backend, catalog as resident_catalog, conversation_stream as resident_conversation_stream, fork_context as resident_fork_context, execution_work as resident_execution_work, lineage as resident_lineage, storage as resident_storage, runtime_domain as resident_runtime_domain, lifecycle_domain as resident_lifecycle_domain, record_domain as resident_record_domain, session_backend_domain as resident_session_backend_domain, watchboard_domain as resident_watchboard_domain, workspace_domain as resident_workspace_domain
from ..domain_ports import execution_port
from .access import ensure_resident_visible_to_actor, manage_refusal
from .settings_contract import stage_runtime_settings
from management_common.actor_identity import canonical_actor_id
from management_portal.execution.providers.catalog import AGENT_PROVIDERS
from management_portal.execution.resident import runtime_settings as resident_runtime_settings
import copy
from contextvars import ContextVar
from functools import wraps
import inspect

from typing import Any, Mapping


_FORK_CREATION = ContextVar('resident_fork_creation', default=None)


def _creation_request(function):
    """Freeze one internal Fork request before it can create files or history."""
    @wraps(function)
    def invoke(*args, **kwargs):
        from ..creation_intents import CreationIntent
        bound = inspect.signature(function).bind(*args, **kwargs)
        bound.apply_defaults()
        actor = canonical_actor_id(bound.arguments['actor'])
        intent = CreationIntent(function.__name__, actor, dict(bound.arguments))
        with intent.open(lambda: {'resident_id': resident_domain_common.new_resident_id()}):
            if intent.snapshot.get('completed'):
                resident = resident_catalog.get_catalog().get(intent.snapshot['resident_id'])
                if resident.get('deleted_at'):
                    raise KeyError(resident['resident_id'])
                ensure_resident_visible_to_actor(resident, actor)
                return _derived_resident_creation_result(resident, resident, actor)
            token = _FORK_CREATION.set(intent)
            try:
                return function(*args, **kwargs)
            finally:
                _FORK_CREATION.reset(token)
    return invoke


def _fork_resident_id():
    intent = _FORK_CREATION.get()
    if intent is None:
        raise RuntimeError('Fork creation requires its request owner')
    return intent.snapshot['resident_id']


def _freeze_fork_child(child):
    intent = _FORK_CREATION.get()
    if intent.snapshot.get('record'):
        child.clear()
        child.update(copy.deepcopy(intent.snapshot['record']))
    else:
        intent.snapshot['record'] = copy.deepcopy(child)
        intent.save()


def _prepare_fork_configuration(child, source, actor, now, settings, reporting):
    """Finalize the child's configuration before freezing or publishing it."""
    from .reporting_policy import normalize, policy_for_record
    from management_portal.execution.accounts.selection_contract import initial_quota_policy
    if settings is not None and not isinstance(settings, dict):
        raise ValueError("settings must be an object")
    current = resident_runtime_domain.read_resident_runtime_settings(child)
    updates = resident_runtime_domain.validate_backend_runtime_updates(child, current, settings or {})
    effective = resident_runtime_settings.merge_settings(current, updates, backend=resident_backend.execution_backend(child), actor=actor, updated_at=now)
    effective.update({key: updates.get(key, default) for key, default in initial_quota_policy().items()})
    stage_runtime_settings(child, effective)
    policy = policy_for_record(source) if reporting is None else normalize(reporting)
    child["reporting"] = {key: policy[key] for key in ("initiative", "quality")}


def _fork_target_backend(source: Mapping[str, Any], provider: str = "") -> str:
    backend = str(provider or resident_backend.execution_backend(source)).strip()
    if backend not in {*AGENT_PROVIDERS, "provider_api"}:
        raise ValueError(f"不支持的 Fork Provider：{backend}")
    return backend


def _persist_derived_resident(
    record: dict[str, Any],
    resident: dict[str, Any],
) -> None:
    """Commit a newly generated Resident without a global lock.

    Generated Residents have unique canonical IDs and canonical records.
    Their Resource identity is delivered from the transactional outbox after
    the canonical Resident fact commits.
    """

    resident_backend.validate_resident_session_identity(resident)
    target_resident_id = resident_lineage.resident_id(resident)
    if not identity_contract.is_valid_id(target_resident_id, "resident"):
        raise ValueError("Resident creation requires a canonical resident_id")
    try:
        existing = resident_catalog.get_catalog().get(target_resident_id)
    except KeyError:
        existing = None
    if existing is not None and str(existing.get("lineage_id") or "").strip() != str(
        resident.get("lineage_id") or record.get("lineage_id") or ""
    ).strip():
        raise RuntimeError(
            f"Resident already exists during derivation: {target_resident_id}"
        )

    try:
        persisted_source = resident_catalog.get_catalog().get(resident_domain_common.record_resident_id(record))
    except KeyError:
        raise KeyError("resident not found") from None
    if str(persisted_source.get("deleted_at") or "").strip():
        raise KeyError("resident not found")
    if str(persisted_source.get("lineage_id") or "").strip() != str(
        record.get("lineage_id") or ""
    ).strip():
        raise RuntimeError("Resident lineage changed during derivation")

    resident_backend.validate_resident_session_identity(resident)
    workspace_record = {
        **record,
        **{key: resident[key] for key in ("owned_workspace_id", "owned_workspace") if key in resident},
        "resident_id": target_resident_id,
        "workspace_bindings": resident.get("workspace_bindings") or [],
        "default_cwd": str(resident.get("default_cwd") or ""),
    }
    resident_record_domain.set_resident_owned_workspace_binding(
        workspace_record,
        resident_id=target_resident_id,
    )
    resident["workspace_bindings"] = workspace_record["workspace_bindings"]
    resident["owned_workspace_id"] = workspace_record["owned_workspace_id"]
    resident["owned_workspace"] = workspace_record["owned_workspace"]
    resident["default_cwd"] = workspace_record["default_cwd"]

    from .. import workspace_dependencies
    intent = _FORK_CREATION.get()
    if intent is None:
        raise RuntimeError('Derived registration requires its creation request')
    resident_payload = resident_record_domain.canonical_derived_resident_record(record, resident)
    resident_payload['schema'] = resident_storage.RESIDENT_RECORD_SCHEMA
    folder = resident_record_domain.resident_folder_path(resident_payload)
    creation = workspace_dependencies.resident_creation(
        target_resident_id, actor=str(resident_payload['created_by']), intent=intent,
        bindings=resident_payload['workspace_bindings'],
    )
    with creation.prepare([(folder, 'directory')]):
        if creation.completed:
            existing = resident_catalog.get_catalog().get(target_resident_id)
            resident.clear()
            resident.update(existing)
            return
        def initialize(_index, stage):
            resident_workspace_domain.ensure_resident_workspace(resident_payload, folder=stage)
            # Message Fork can place the child under a different parent. Its
            # Watchboard still comes from the context source, not that parent.
            context_source_id = resident.get("context_source_resident_id")
            watchboard_source = (resident_catalog.get_catalog().get(context_source_id)
                                 if context_source_id else record)
            resident_watchboard_domain.inherit_watchboard(watchboard_source, resident_folder=stage)
            source_identity = resident_record_domain.resident_instructions_path(watchboard_source)
            if source_identity.is_file():
                (stage / resident_domain_common.RESIDENT_INSTRUCTIONS_FILE).write_text(
                    source_identity.read_text(encoding='utf-8'), encoding='utf-8')
        creation.publish(initialize)
        with resident_catalog.get_catalog().state_store.database.transaction() as connection:
            with creation.registration(connection):
                workspace_dependencies.validate_creation_bindings(
                    creation, resident_payload['workspace_bindings'], connection=connection,
                    legacy=creation.workspace_dependencies is None,
                )
                resident_record_domain.save_resident_record(resident_payload)
                from .. import followup_tasks
                pending = followup_tasks.branch_attachment.get()
                if pending and pending[0] == resident_payload["lineage_id"] and pending[1] == record["resident_id"]:
                    followup_tasks.stage(connection, "branch_attachment", target_resident_id,
                                         lineage_id=pending[0], source=pending[1], edge_id=pending[2], resident_id=target_resident_id,
                                         actor=resident_payload["created_by"])
                intent.complete(connection)
                if creation.lifecycle:
                    from management_common.resource.lifecycle import current_lifecycle
                    connection.execute(f'INSERT INTO "{creation.lifecycle.db.schema}".allocations(resource_id,scope_id) '
                                       'VALUES (%s,%s) ON CONFLICT DO NOTHING',
                                       (resident_payload['owned_workspace_id'], current_lifecycle()))

    from management_portal.society_service.changes import resident_changed

    resident_changed(target_resident_id, scope="identity")


def _queue_derived_resident_session_creation(
    record: dict[str, Any],
    resident: dict[str, Any],
    actor: str,
) -> dict[str, Any]:
    if resident_backend.record_session_id(resident):
        return resident
    target_resident_id = str(resident.get("resident_id") or "")
    agent_data_fork = resident.pop("_pending_agent_data_fork", None)
    operation = "context_fork_create"
    resident["session_state"] = "creating"
    resident["last_error"] = ""
    resident.pop("last_runtime_error", None)
    resident["updated_at"] = resident_domain_common.now_iso()
    if isinstance(agent_data_fork, dict):
        # The database history is part of creating the identity, not Provider
        # startup. This also makes a just-created branch a valid Fork source.
        resident_session_backend_domain.materialize_agent_data_fork(target_resident_id, agent_data_fork, actor)
    _persist_derived_resident(record, resident)
    exact_record = resident_record_domain.find_resident(target_resident_id)
    if not exact_record:
        raise RuntimeError("new Resident was not persisted")
    existing = resident_execution_work.read(exact_record)
    if resident_execution_work.is_active(existing) and str(existing.get("operation") or "") == operation:
        if isinstance(agent_data_fork, dict) and not isinstance(
            existing.get("agent_data_fork"),
            dict,
        ):
            existing["agent_data_fork"] = agent_data_fork
            resident_execution_work.write(exact_record, existing)
        return resident
    now = resident_domain_common.now_iso()
    if str(existing.get("operation") or "") == operation:
        job = dict(existing)
        job.update({
            "error": "",
            "updated_at": now,
        })
        job.pop("outcome", None)
        job.pop("finished_at", None)
        job.pop("runtime_error", None)
    else:
        job = {
            "operation": operation,
            "resident_id": target_resident_id,
            "actor": actor,
            "started_at": now,
            "updated_at": now,
            "error": "",
            "queue": [],
        }
        resident_execution_work.ensure_execution_id(job)
    if isinstance(agent_data_fork, dict):
        job["agent_data_fork"] = agent_data_fork
    resident_execution_work.write(exact_record, job)
    return resident


def _ensure_derived_resident_session(
    record: dict[str, Any],
    resident: dict[str, Any],
    actor: str,
) -> dict[str, Any]:
    _freeze_fork_child(resident)
    ensure_resident_supports_forks(record)
    resident.pop("backend_start_deferred", None)
    resident.pop("backend_start_gate", None)
    execution_backend = resident_backend.execution_backend(resident)
    definition = AGENT_PROVIDERS.get(execution_backend)
    resident.update({
        "backend": execution_backend,
        "session_state": "active",
        "last_error": "",
        "updated_at": resident_domain_common.now_iso(),
    })
    from .default_backend import awaits_account_choice
    if awaits_account_choice(resident):
        resident_session_backend_domain.materialize_pending_agent_data_fork(resident, actor)
        _persist_derived_resident(record, resident)
        return resident
    if definition and not resident_backend.record_session_id(resident) and "create" in definition.operations:
        return _queue_derived_resident_session_creation(
            record,
            resident,
            actor,
        )
    if definition and not resident_backend.record_session_id(resident) and not definition.resume_without_session:
        raise ValueError(
            f"{definition.label} cannot create a fresh context-seeded session"
        )
    resident_session_backend_domain.materialize_pending_agent_data_fork(resident, actor)
    _persist_derived_resident(record, resident)
    return resident


def _next_fork_number(record: dict, actor: str) -> int:
    registry = resident_lineage.snapshot(record)
    return 1 + len(resident_runtime_domain.managed_derived_residents(record, registry, actor))


def _create_resident_by_full_context_fork(
    record: dict,
    actor: str,
    *,
    lineage_source: str = "",
    backend_route_id: str = "",
    provider: str = "",
    defer_backend_start: bool = False,
    fork_title: str = "",
    settings: dict[str, Any] | None = None,
    reporting: dict[str, Any] | None = None,
    compact_context: bool = False,
) -> dict[str, Any]:
    """Create a full Fork from a frozen PostgreSQL effective-context snapshot."""

    ensure_resident_supports_forks(record)
    target_backend = _fork_target_backend(record, provider)
    actor_id = canonical_actor_id(actor)
    now = resident_domain_common.now_iso()
    # Freeze the effective model window before publishing the child. Chat and
    # the audit trace are copied independently and are not an input fallback.
    context_snapshot = resident_fork_context.require_snapshot(_fork_provider_context_snapshot(record))
    if compact_context:
        definition = AGENT_PROVIDERS.get(target_backend)
        if definition is None or not definition.seeded_compaction:
            raise ValueError(f"目标 Provider {target_backend} 不支持压缩继承")
        if not context_snapshot.get("segments"):
            raise ValueError("压缩继承需要非空的有效模型上下文")
    target_resident_id = _fork_resident_id()

    child = {
        "resident_id": target_resident_id,
        "title": str(fork_title or "").strip()
        or f"派生 Resident {_next_fork_number(record, actor_id)} · {resident_domain_common.date_part(now)}",
        "title_origin": "custom" if str(fork_title or "").strip() else "generated",
        "session_state": "active",
        "created_by": actor_id,
        "created_at": now,
        "updated_at": now,
        "last_interaction_at": now,
        "forked_from_at": now,
        "source_resident_id": resident_domain_common.record_resident_id(record),
        "context_source_resident_id": resident_domain_common.record_resident_id(record),
        "backend": target_backend,
        "last_error": "",
    }
    inherit_derived_resident_runtime_from_source(
        record,
        child,
        record,
        None,
        actor_id,
        now,
    )
    resident_runtime_domain.assign_derived_resident_account_route(
        record,
        child,
        record,
        requested_account_id=backend_route_id,
    )
    _prepare_fork_configuration(child, record, actor_id, now, settings, reporting)
    complete_derived_resident_identity(
        record,
        child,
        actor_id,
        lineage_source or "fork:full_context",
        now,
    )
    child["fork_mode"] = "full"
    if compact_context:
        child.update({
            "fork_mode": "compacted",
            "context_compaction_policy": "before_first_turn",
            "context_compaction_state": "pending",
        })
    stage_agent_data_fork(
        child,
        str(child["source_resident_id"]),
        segment_ids=[item["segment_id"] for item in context_snapshot["segments"]],
    )
    if defer_backend_start:
        _freeze_fork_child(child)
        resident_session_backend_domain.materialize_pending_agent_data_fork(child, actor_id)
        child["updated_at"] = resident_domain_common.now_iso()
        _persist_derived_resident(record, child)
        return child
    return _ensure_derived_resident_session(
        record,
        child,
        actor_id,
    )


def _derived_resident_creation_result(
    record: dict[str, Any],
    resident: dict[str, Any],
    actor: str,
) -> dict[str, Any]:
    """Return the stable result of a Resident derivation operation."""

    created_resident_id = resident_lineage.resident_id(resident)
    selected_resident = {
        "resident_id": created_resident_id,
        "title": str(resident.get("title") or created_resident_id),
        "created_at": str(resident.get("created_at") or ""),
        "updated_at": str(resident.get("updated_at") or ""),
        "user_message_count": resident_lifecycle_domain.resident_user_message_count(created_resident_id),
        "backend_binding": derived_resident_backend_binding(record, resident),
    }
    return {
        "schema": "tfi.resident-creation-result.v1",
        "resident_id": created_resident_id,
        **selected_resident,
    }


@_creation_request
def create_resident_full_context_fork(
    source_resident_id: str,
    actor: str,
    lineage_source: str = "",
    *,
    backend_route_id: str = "",
    provider: str = "",
    defer_backend_start: bool = False,
    fork_title: str = "",
    settings: dict[str, Any] | None = None,
    reporting: dict[str, Any] | None = None,
) -> dict[str, Any]:
    actor_id = canonical_actor_id(actor)
    if not actor_id:
        raise ValueError("需要登录后执行 Fork")
    with resident_lineage.access_snapshot_scope():
        source = resident_record_domain.resolve_resident_runtime_target(
            source_resident_id,
            actor_id,
            require_visible=True,
        )
        record = source.record
        ensure_resident_supports_forks(record)
        child = _create_resident_by_full_context_fork(
            record,
            actor_id,
            lineage_source=lineage_source or "fork:full_context",
            backend_route_id=backend_route_id,
            provider=provider,
            defer_backend_start=defer_backend_start,
            fork_title=fork_title,
            settings=settings, reporting=reporting,
        )
    return _derived_resident_creation_result(record, child, actor_id)


@_creation_request
def create_resident_compacted_context_fork(
    source_resident_id: str,
    actor: str,
    lineage_source: str = "",
    *,
    backend_route_id: str = "",
    provider: str = "",
    fork_title: str = "",
    settings: dict[str, Any] | None = None,
    reporting: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a child whose frozen effective context is compacted before use."""

    actor_id = canonical_actor_id(actor)
    if not actor_id:
        raise ValueError("需要登录后执行 Fork")
    with resident_lineage.access_snapshot_scope():
        source = resident_record_domain.resolve_resident_runtime_target(
            source_resident_id,
            actor_id,
            require_visible=True,
        )
        record = source.record
        ensure_resident_supports_forks(record)
        child = _create_resident_by_full_context_fork(
            record,
            actor_id,
            lineage_source=lineage_source or "fork:compacted-context",
            backend_route_id=backend_route_id,
            provider=provider,
            fork_title=fork_title,
            settings=settings, reporting=reporting,
            compact_context=True,
        )
    return _derived_resident_creation_result(record, child, actor_id)


def _message_matches_selector(
    item: Mapping[str, Any],
    selector: Mapping[str, Any],
) -> bool:
    message_id = str(selector.get("message_id") or "").strip()
    if not message_id:
        raise ValueError("message_id is required")
    return str(item.get("message_id") or "") == message_id


def _fork_provider_context_snapshot(
    record: Mapping[str, Any], *, through_message_id: str = "", through_turn_id: str = "",
    recent_turns: int = 0, require_round_count: bool = False,
) -> dict[str, Any]:
    return execution_port.agent_context_snapshot(resident_domain_common.record_resident_id(record),
        through_message_id=through_message_id, through_turn_id=through_turn_id,
        recent_turns=recent_turns, require_round_count=require_round_count, references_only=True)


@_creation_request
def create_resident_fork_from_message(
    source_resident_id: str,
    actor: str,
    selector: dict[str, Any],
    target_lineage_resident_id: str = "",
    lineage_source: str = "",
    *,
    backend_route_id: str = "",
    provider: str = "",
    fork_title: str = "",
    settings: dict[str, Any] | None = None,
    reporting: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from . import access as resident_access
    actor_id = canonical_actor_id(actor)
    if not actor_id:
        raise ValueError("需要登录后执行 Fork")
    with resident_lineage.access_snapshot_scope():
        source = resident_record_domain.resolve_resident_runtime_target(
            source_resident_id,
            actor_id,
            require_visible=True,
        )
        record = source.record
        ensure_resident_supports_forks(record)
        ensure_resident_visible_to_actor(record, actor_id)
        messages = resident_conversation_stream.get_repository().messages_through_turn(
            source.resident_id,
            [selector.get("message_id")],
            limit=resident_domain_common.MAX_TIMELINE_ITEMS,
        )
        target_index = next(
            (
                idx
                for idx, item in enumerate(messages)
                if _message_matches_selector(item, selector)
            ),
            -1,
        )
        if target_index < 0:
            raise ValueError("未找到所选消息")
        target_item = messages[target_index]
        if str(target_item.get("role") or "") != "user":
            raise ValueError("只能从用户消息执行 Fork")
        target_message_id = str(target_item.get("message_id") or "")
        target_id = str(target_lineage_resident_id or "").strip()
        target_record = record
        if target_id and target_id != str(record.get("resident_id") or ""):
            target_record = resident_record_domain.find_resident(target_id)
            if not target_record:
                raise KeyError("target resident not found")
            ensure_resident_visible_to_actor(target_record, actor_id)
            if not resident_access.can_manage(target_record, actor_id):
                raise manage_refusal(target_record)
        now = resident_domain_common.now_iso()
        target_resident_id = _fork_resident_id()

        snapshot = _fork_provider_context_snapshot(
            record,
            through_message_id=target_message_id,
        )
        if not snapshot:
            raise ValueError("Fork 截止位置缺少有效模型上下文")
        # Conversation owns its display boundary. Its canonical Messages do
        # not carry Provider IDs; retain the selected turn's existing replies,
        # not just the input, without using Chat text as model context.
        segments = snapshot["segments"]
        child = {
            "resident_id": target_resident_id,
            "title": str(fork_title or "").strip()
            or f"Fork from here {_next_fork_number(target_record, actor_id)} · {resident_domain_common.date_part(now)}",
            "title_origin": "custom" if str(fork_title or "").strip() else "generated",
            "session_state": "active",
            "created_by": actor_id,
            "created_at": now,
            "updated_at": now,
            "last_interaction_at": now,
            "forked_from_at": now,
            "backend": _fork_target_backend(record, provider),
            "last_error": "",
            "fork_mode": "message",
            "source_resident_id": str(target_record["resident_id"]),
            "context_source_resident_id": source.resident_id,
            "source_message_id": target_message_id,
        }
        inherit_derived_resident_runtime_from_source(
            target_record,
            child,
            record,
            None,
            actor_id,
            now,
        )
        resident_runtime_domain.assign_derived_resident_account_route(
            target_record,
            child,
            record,
            requested_account_id=backend_route_id,
        )
        _prepare_fork_configuration(child, record, actor_id, now, settings, reporting)
        complete_derived_resident_identity(
            target_record,
            child,
            actor_id,
            lineage_source or ("branch:message" if target_record is not record else "fork:message"),
            now,
        )
        stage_agent_data_fork(
            child,
            source.resident_id,
            segment_ids=[item["segment_id"] for item in segments],
        )
        child = _ensure_derived_resident_session(target_record, child, actor_id)
    return _derived_resident_creation_result(target_record, child, actor_id)


@_creation_request
def create_resident_context_fork(
    source_resident_id: str,
    actor: str,
    turns: int,
    lineage_source: str = "",
    *,
    backend_route_id: str = "",
    provider: str = "",
    fork_title: str = "",
    settings: dict[str, Any] | None = None,
    reporting: dict[str, Any] | None = None,
) -> dict[str, Any]:
    actor_id = canonical_actor_id(actor)
    if not actor_id:
        raise ValueError("需要登录后执行 Fork")
    from ..resident_fork_modes import selection
    _, turn_count = selection("recent", turns)
    with resident_lineage.access_snapshot_scope():
        source = resident_record_domain.resolve_resident_runtime_target(
            source_resident_id,
            actor_id,
            require_visible=True,
        )
        record = source.record
        ensure_resident_supports_forks(record)
        ensure_resident_visible_to_actor(record, actor_id)
        context_snapshot = _fork_provider_context_snapshot(record, recent_turns=turn_count, require_round_count=True)
        if not context_snapshot:
            raise ValueError("Fork 来源缺少有效模型上下文")
        segments = context_snapshot["segments"]
        now = resident_domain_common.now_iso()
        target_resident_id = _fork_resident_id()

        child = {
            "resident_id": target_resident_id,
            "title": str(fork_title or "").strip()
            or f"Fork-{turn_count} {_next_fork_number(record, actor_id)} · {resident_domain_common.date_part(now)}",
            "title_origin": "custom" if str(fork_title or "").strip() else "generated",
            "session_state": "active",
            "created_by": actor_id,
            "created_at": now,
            "updated_at": now,
            "last_interaction_at": now,
            "forked_from_at": now,
            "backend": _fork_target_backend(record, provider),
            "last_error": "",
            "fork_mode": "recent",
            "recent_rounds": turn_count,
            "source_resident_id": source.resident_id,
            "context_source_resident_id": source.resident_id,
        }
        inherit_derived_resident_runtime_from_source(
            record,
            child,
            record,
            None,
            actor_id,
            now,
        )
        resident_runtime_domain.assign_derived_resident_account_route(
            record,
            child,
            record,
            requested_account_id=backend_route_id,
        )
        _prepare_fork_configuration(child, record, actor_id, now, settings, reporting)
        complete_derived_resident_identity(
            record,
            child,
            actor_id,
            lineage_source or "fork:recent_context",
            now,
        )
        stage_agent_data_fork(child, source.resident_id,
            segment_ids=[item["segment_id"] for item in segments])
        child = _ensure_derived_resident_session(record, child, actor_id)
    return _derived_resident_creation_result(record, child, actor_id)


def initialize_resident_context_from_source(
    record: dict[str, Any],
    source_resident_id: str,
    fork_mode: str,
    actor: str,
    preparation_id: str = "",
    *,
    recent_rounds: int | None = None,
    message: dict[str, Any] | None = None,
) -> None:
    """Freeze registration's inherited context without starting a Provider.

    The first accepted input owns session creation and context delivery. This
    path prepares identity/history only; explicit Fork initialization keeps
    its separate lifecycle and recovery owner.
    """
    source_target = resident_record_domain.resolve_resident_runtime_target(
        source_resident_id,
        actor,
        require_visible=True,
    )
    source = source_target.record
    from ..resident_fork_modes import selection
    mode, rounds = selection(fork_mode, recent_rounds)
    message_id = ""
    if mode == "message":
        if not isinstance(message, dict) or set(message) != {"message_id"} or not message["message_id"]:
            raise ValueError("fork_mode=message 需要 message.message_id")
        message_id = str(message["message_id"])
        messages = resident_conversation_stream.get_repository().messages_through_turn(
            source_resident_id, [message_id], limit=resident_domain_common.MAX_TIMELINE_ITEMS)
        selected = next((item for item in messages if item.get("message_id") == message_id), None)
        if selected is None or selected.get("role") != "user":
            raise ValueError("只能从有效用户消息执行 Fork")
    elif message is not None:
        raise ValueError("message 只用于 fork_mode=message")
    snapshot = resident_fork_context.require_snapshot(_fork_provider_context_snapshot(
        source, recent_turns=rounds or 0, require_round_count=mode == "recent",
        through_message_id=message_id))
    if mode == "compacted":
        definition = AGENT_PROVIDERS.get(resident_backend.execution_backend(record))
        if definition is None or not definition.seeded_compaction or not snapshot.get("segments"):
            raise ValueError("压缩继承需要非空有效上下文和支持压缩的目标 Provider")
        record.update(context_compaction_policy="before_first_turn", context_compaction_state="pending")
    if mode == "recent":
        record["recent_rounds"] = rounds
    if message_id:
        record["source_message_id"] = message_id
    segments = snapshot["segments"]
    stage_agent_data_fork(record, resident_domain_common.record_resident_id(source),
        segment_ids=[item["segment_id"] for item in segments])
    record.update({
        "source_resident_id": resident_domain_common.record_resident_id(source),
        "context_source_resident_id": resident_domain_common.record_resident_id(source),
        "forked_from_at": resident_domain_common.now_iso(),
    })
    record["fork_mode"] = mode
    record["session_state"] = "pending_create"
    record["updated_at"] = resident_domain_common.now_iso()


def derived_resident_backend_binding(
    record: dict[str, Any],
    resident: dict[str, Any],
) -> dict[str, Any]:
    backend = str(resident.get("backend") or record.get("backend") or "codex").strip().lower()
    binding = {
        "backend": backend or "codex",
        "provider_profile": str(resident.get("backend_route_id") or record.get("backend_route_id") or ""),
    }
    account_id = str(resident.get("backend_route_id") or "")
    if account_id:
        binding["backend_route_id"] = account_id
    return binding


def complete_derived_resident_identity(
    record: dict[str, Any],
    resident: dict[str, Any],
    actor_id: str,
    lineage_source: str = "",
    now: str = "",
) -> dict[str, Any]:
    resident.setdefault("lineage_id", resident_lineage.lineage_id(record))
    resident.setdefault("source_resident_id", resident_domain_common.record_resident_id(record))
    if actor_id:
        resident.setdefault("created_by", actor_id)
    if now:
        resident.setdefault("created_at", now)
        resident.setdefault("updated_at", now)
    canonical = resident_record_domain.canonical_derived_resident_record(record, resident)
    resident.clear()
    resident.update(canonical)
    return resident


def inherit_derived_resident_runtime_from_source(
    target_record: dict[str, Any],
    resident: dict[str, Any],
    source_record: dict[str, Any],
    source_resident: dict[str, Any] | None,
    actor: str,
    now: str,
) -> None:
    actor_id = canonical_actor_id(actor)
    source_settings = (
        resident_runtime_domain.derived_resident_runtime_defaults(source_record, source_resident, actor)
        if source_resident
        else resident_runtime_domain.read_resident_runtime_settings(source_record)
    )
    # A setting the source leaves to its Provider's default (model, effort)
    # stays unset, so the fork runs with the same default.
    source_effective = resident_runtime_settings.effective_settings(source_settings, backend=resident_backend.execution_backend(source_record))
    target_backend = resident_backend.execution_backend(resident)
    same_provider = target_backend == resident_backend.execution_backend(source_record)
    if not same_provider:
        # Carry portable policy across Providers. Model, effort and native
        # options belong to the target Provider's configuration owner.
        source_effective = {key: value for key, value in source_effective.items()
                            if key not in {"model", "reasoning_effort", "service_tier",
                                           "collaboration_mode", "backend_options"}}
        definition = AGENT_PROVIDERS.get(target_backend)
        if definition:
            capabilities = definition.runtime_capabilities()
            from management_portal.execution.resident.runtime_settings import carried_permission_preset
            carried = carried_permission_preset(source_effective.get("permission_preset"), capabilities["permission_presets"])
            if carried:
                source_effective["permission_preset"] = carried
            else:
                source_effective.pop("permission_preset", None)
            if "subagents" not in capabilities["harness_capabilities"]:
                source_effective["allow_subagents"] = False
        else:
            source_effective.pop("permission_preset", None)
            source_effective["allow_subagents"] = False
        context = source_effective.get("prompt_context") or {}
        source_effective["prompt_context"] = {"system_prompt": context.get("system_prompt", "")}
    target_settings = resident_runtime_domain.derived_resident_runtime_defaults(
        target_record,
        resident,
        actor,
        base_runtime_settings=resident_runtime_domain.resident_runtime_defaults(resident) if not same_provider else None,
    )
    # Every setting of the source session, not only the model: reasoning
    # effort, service tier, permission preset, sandbox and approvals, Harness
    # features, initial instructions, subagents and collaboration mode.
    inherited = resident_runtime_domain.fork_runtime_settings(
        source_effective, target_settings, backend=target_backend,
        actor=actor, updated_at=now,
    )
    stage_runtime_settings(resident, resident_runtime_settings.mark_portal_manual_authority(
        inherited, backend=target_backend,
        actor=actor,
        updated_at=now,
    ))
    binding_source = source_resident if source_resident is not None else source_record
    bindings = binding_source.get("workspace_bindings") or []
    from management_portal.resources import get_resource_service
    rows = get_resource_service().workspace_rows([item["workspace_id"] for item in bindings]) if bindings else {}
    project_id = binding_source.get("project_id")
    resident["workspace_bindings"] = [
        copy.deepcopy(item) for item in bindings
        if not project_id or rows.get(item["workspace_id"], {}).get("owner_id") != project_id
    ]
    resident_runtime_domain.stamp_derived_resident_runtime_defaults(
        target_record,
        resident,
        actor=actor_id,
    )
    target_resident_id = str(resident.get("resident_id") or "").strip()
    if not target_resident_id:
        target_resident_id = resident_domain_common.new_resident_id()
        resident["resident_id"] = target_resident_id
    identity_contract.validate_id(target_resident_id, "resident")
    resident["resident_id"] = target_resident_id
    resident["lineage_id"] = resident_lineage.lineage_id(target_record)
    resident["source_resident_id"] = str(
        resident.get("source_resident_id")
        or (source_resident or {}).get("resident_id")
        or resident_domain_common.record_resident_id(source_record)
    )
    inherited_record = {
        **target_record,
        "resident_id": str(resident.get("resident_id") or ""),
        "workspace_bindings": resident.get("workspace_bindings") or [],
    }
    resident_record_domain.set_resident_owned_workspace_binding(
        inherited_record,
        resident_id=str(resident.get("resident_id") or ""),
    )
    resident["workspace_bindings"] = inherited_record["workspace_bindings"]
    resident["owned_workspace_id"] = inherited_record["owned_workspace_id"]
    resident["owned_workspace"] = inherited_record["owned_workspace"]
    resident["default_cwd"] = inherited_record["default_cwd"]


def stage_agent_data_fork(
    resident: dict[str, Any], source_agent_id: str, *, segment_ids: list[str],
) -> None:
    # An ephemeral creation command. After commit the child's trace owns context.
    resident["_pending_agent_data_fork"] = {
        "source_agent_id": source_agent_id,
        "target_agent_id": str(resident["resident_id"]),
        "segment_ids": list(segment_ids),
    }


def ensure_resident_supports_forks(record: dict[str, Any]) -> None:
    if not resident_execution_provider.provider_for(
        record
    ).capabilities.supports_fork:
        raise ValueError("该 Resident ExecutionProvider 不支持 fork")
