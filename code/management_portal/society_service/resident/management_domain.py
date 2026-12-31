"""Resident domain responsibilities: management.

Rename, retitle, move identities, change state, reset context."""
from __future__ import annotations
from management_common.clock import utc_now
from contextlib import ExitStack
from typing import Any, Callable, Mapping
import copy
from management_common.actor_identity import canonical_actor_id
from management_portal.permission_system.access.portal_access_control import get_portal_access_store
from ...identity import resource_ids as identity_contract; from .. import invariant_locks; from . import backend as resident_backend, catalog as resident_catalog, conversation_projection_domain as resident_conversation_projection_domain, conversation_stream as resident_conversation_stream, domain_common as resident_domain_common, execution_work as resident_execution_work, input_queue_domain as resident_input_queue_domain, intake_domain as resident_intake_domain, lifecycle_domain as resident_lifecycle_domain, lineage as resident_lineage, record_domain as resident_record_domain, state as resident_state, workspace_domain as resident_workspace_domain
from ..domain_ports import resident_lineage_host_port
from .access import ensure_resident_visible_to_actor, readable_records


def derived_resident_title_is_generated(resident: Mapping[str, Any]) -> bool:
    origin = str(resident.get("title_origin") or "").strip().lower()
    if origin:
        return origin == "generated"
    return resident_conversation_projection_domain.is_generated_derived_resident_title(resident.get("title"))


def _commit_manual_resident_intake_state(
    record: dict[str, Any], next_state: str, *, allow_quota_override: bool,
) -> dict[str, Any]:
    """Commit a human choice under the caller's Resident lock and authorization."""
    policy = resident_record_domain.resident_quota_override(record)
    commit_configuration = False
    transition = record.get("intake_transition_id") or ""
    if next_state == resident_state.INTAKE_CLOSED and policy.get("enabled"):
        record["quota_reserve_override"] = {
            "binding_id": policy["binding_id"], "enabled": False, "revision": policy["revision"] + 1,
        }
        commit_configuration = True
    elif (allow_quota_override and next_state == resident_state.INTAKE_OPEN
          and record.get("intake_open") is False and transition.startswith("quota:")
          and not transition.startswith("quota:rejected:")):
        import time
        from ..domain_ports import execution_port
        from .account_policy import resident_account
        from .quota_observation import observed_intake

        account = resident_account(record, execution_port.service().accounts()["accounts"])
        quota = account.get("quota_reserve") or {}
        if observed_intake(account, time.time()) == "closed" and not quota.get("used_up"):
            record["quota_reserve_override"] = {
                "binding_id": resident_backend.execution_binding_id(record), "enabled": True,
                "revision": int(policy.get("revision") or 0) + 1,
                "threshold_scope": {"account_id": account["account_id"], "valid_until": quota.get("valid_until")},
            }
            commit_configuration = True
    return resident_input_queue_domain.commit_resident_intake_state(
        record, next_state, commit_configuration=commit_configuration,
    )


def _change_resident_intake_state(
    resident_id: str,
    actor: str,
    intake_state: str,
    *,
    allow_quota_override: bool = True,
) -> dict[str, Any]:
    actor_id = canonical_actor_id(actor)
    if not actor_id:
        raise ValueError("需要登录后切换 Agent 接单状态")
    next_state = str(intake_state or "").strip().lower()
    if next_state not in resident_state.INTAKE_VALUES:
        raise ValueError("intake_state 必须是 open 或 closed")
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident_canonical(resident_id)
        if not record:
            raise KeyError("resident not found")
        ensure_resident_visible_to_actor(record, actor_id)
        if (next_state == resident_state.INTAKE_OPEN and not allow_quota_override
                and resident_record_domain.lifecycle_operations().pending(resident_id)):
            return {"intake_state": resident_record_domain.resident_intake_state(record),
                    "quota_override_pending": False}
        human_actor = not actor_id.startswith("resident_") and not get_portal_access_store().is_service_actor(actor_id)
        result = _commit_manual_resident_intake_state(
            record, next_state, allow_quota_override=human_actor and allow_quota_override,
        )
    result["quota_override_pending"] = False
    if next_state == resident_state.INTAKE_OPEN:
        from ..lifecycle import notify_execution_binding
        notify_execution_binding(resident_id)
    return result


def transition_resident_state(
    resident_id: str,
    actor: str,
    *,
    state_domain: str = resident_state.INTAKE_DOMAIN,
    transition: str,
    allow_quota_override: bool = True,
) -> dict[str, Any]:
    domain = str(state_domain or "").strip().lower() or resident_state.INTAKE_DOMAIN
    if domain != resident_state.INTAKE_DOMAIN:
        raise ValueError(f"Resident state module 不拥有状态域：{domain}")
    target = resident_record_domain.resolve_resident_runtime_target(
        resident_id,
        actor,
        require_visible=True,
    )
    result = _change_resident_intake_state(
        target.resident_id,
        actor,
        resident_state.intake_state_for_transition(transition),
        allow_quota_override=allow_quota_override,
    )
    result["resident_id"] = target.resident_id
    return dict(result)


def reset_resident_context(
    resident_id: str, actor: str, *, active_execution_policy: str = "reject", idempotency_key: str = "",
) -> dict:
    """Reset now or admit a durable wait at the next input boundary."""

    from . import deferred_restart as resident_deferred_restart
    from .session_preservation import check_replay
    actor_id = canonical_actor_id(actor)
    if not actor_id:
        raise ValueError("需要登录后清空上下文")
    if active_execution_policy not in {"reject", "wait"}:
        raise ValueError("active_execution_policy 必须是 reject 或 wait")
    payload = {"operation": "clear_context", "active_execution_policy": active_execution_policy,
               "idempotency_key": idempotency_key}
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident(resident_id)
        if not record:
            raise KeyError("resident not found")
        state = record.get("session_restart") or {}
        if idempotency_key and state.get("request_id") == idempotency_key:
            if state.get("submitted_by") != actor_id:
                raise ValueError("Session operation id refers to a different caller")
            check_replay(state, payload)
            receipt = _context_clear_receipt(state)
            cleanup_id = receipt.get("cleanup_operation_id")
            if cleanup_id:
                receipt["cleanup_pending"] = resident_record_domain.lifecycle_operations().pending(
                    resident_id, operation_id=cleanup_id,
                )
            return receipt
        deferred = resident_deferred_restart.pending(record)
        if ((deferred and not resident_deferred_restart.release_finished(record, deferred))
                or resident_record_domain.lifecycle_operations().pending(resident_id)):
            raise ValueError("Resident 生命周期操作正在完成，请稍后重试")
        job = resident_execution_work.read(record)
        if active_execution_policy == "wait":
            binding = resident_backend.session_record(record)
            provider, route = resident_backend.resident_account_key(record, binding)
            result = resident_deferred_restart.schedule(
                record, actor_id, payload, {"provider": provider, "account_id": route},
                {"operation": "clear_context", "target_provider": provider, "target_account": route,
                 "context_strategy": "clear", "active_execution_policy": "wait"},
            )
            return _context_clear_receipt(result)
        if resident_execution_work.is_active(job):
            raise ValueError("当前仍有任务正在排队或处理，停止或完成后再清空上下文")
        operation_id = _commit_context_clear(record, actor_id, job)
    return resident_input_queue_domain.resident_operation_result(
        resident_id, reset=True, cleanup_pending=True, operation_id=operation_id,
    )


def _context_clear_receipt(state: Mapping[str, Any]) -> dict[str, Any]:
    return {key: copy.deepcopy(state[key]) for key in (
        "resident_id", "operation", "operation_id", "restart_id", "status", "phase",
        "context_result", "cleanup_operation_id", "reset",
    ) if key in state}


def apply_deferred_context_clear(resident_id: str, request_id: str) -> bool:
    """Advance the authorized clear receipt under the same lock as submission."""

    from . import deferred_restart as resident_deferred_restart, restart_handoff as resident_restart_handoff
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident(resident_id) or {}
        deferred = resident_deferred_restart.pending(record)
        if not resident_deferred_restart.waiting_to_clear(record) or deferred.get("request_id") != request_id:
            return False
        job = resident_execution_work.read(record)
        if resident_execution_work.is_active(job) and not resident_restart_handoff.can_preserve(record, job):
            return True
        if resident_record_domain.lifecycle_operations().pending(resident_id):
            return True
        _commit_context_clear(record, deferred["actor"], job, deferred=deferred)
    return False


def _commit_context_clear(record: dict, actor: str, job: dict, *, deferred: dict | None = None) -> str:
    from . import deferred_restart as resident_deferred_restart
    resident_id = record["resident_id"]
    now = resident_domain_common.now_iso()
    next_record = copy.deepcopy(record)
    next_record.update({"session_state": "ready", "last_error": "", "updated_at": now})
    # The boundary excludes the old Session and every pending memory handoff.
    next_record["context_reset_at"] = utc_now().isoformat(
        timespec="milliseconds").replace("+00:00", "Z")
    for key in (
        "last_token_usage", "last_token_usage_at",
        "last_runtime_error", "last_turn_usage", "last_turn_usage_at",
        "last_model_context_window", "session_created_via",
    ):
        next_record.pop(key, None)
    resident_record_domain.validated_resident_record_payload(next_record)
    repository = resident_conversation_stream.get_repository()
    steps = [{
        "kind": "context_archive", "resident_id": resident_id,
        "archived_at": now, "message_ids": repository.context_reset_boundary(resident_id),
        "reset_at": next_record["context_reset_at"], "actor": actor,
        "trace_position": repository.agent_data.trace_length(resident_id),
    }, resident_lifecycle_domain.resident_release_step(record, actor)]

    def commit() -> str:
        cleanup_id = resident_record_domain.lifecycle_operations().enqueue(resident_id, steps)
        if not resident_execution_work.is_active(job) and not resident_execution_work.normalized_queue(job):
            resident_execution_work.clear(record)
        if deferred:
            state = next_record["session_restart"]
            state.update(status="completed", phase="completed", context_result="cleared", reset=True,
                         cleanup_operation_id=cleanup_id, completed_at=now)
            state.pop("context_before_clear", None)
            resident_deferred_restart.release(next_record, deferred)
        else:
            resident_record_domain.save_resident_record(next_record)
            from management_portal.hatg.owner_outcomes import confirmed
            with resident_catalog.get_catalog().state_store.database.read_current() as connection:
                confirmed("ClearContext", {"resident_id": resident_id},
                          {"resident_id": resident_id, "operation_id": cleanup_id,
                           "reset": True, "cleanup_pending": True}, connection=connection)
        return cleanup_id

    return resident_catalog.get_catalog().state_store.transaction(commit)


def rename_resident_title(
    resident_id: str,
    actor: str,
    title: str | None,
    *, description: str | None = None,
) -> dict[str, Any]:
    target = resident_record_domain.resolve_resident_runtime_target(
        resident_id,
        actor,
        require_visible=True,
    )

    def commit() -> dict[str, Any]:
        result = _rename_resident_title_record(target.resident_id, actor, title, description=description)
        if title is not None:
            resident_lineage_host_port.commit_resident_title_projection(target.resident_id, str(result.get("title") or ""), actor)
        return dict(result)

    with invariant_locks.lineage_scope(
        resident_lineage.lineage_id(target.record), operation="resident.rename",
    ), resident_record_domain.state_lock(resident_id):
        return resident_catalog.get_catalog().state_store.transaction(commit)


def _set_resident_title_locked(
    record: dict[str, Any],
    title: str,
    *,
    origin: str,
) -> dict[str, Any]:
    resident_intake_domain.require_no_pending_lifecycle(str(record.get("resident_id") or ""))
    previous_workspace_path = str(record.get("workspace_path") or "")
    record["title"] = title
    record["title_origin"] = origin
    record["updated_at"] = resident_domain_common.now_iso()
    resident_record_domain.apply_resident_resource_identity(record)
    resident_record_domain.require_resident_owned_workspace_binding(record)
    resident_workspace_domain.ensure_resident_workspace(record)
    resident_workspace_domain.refresh_resident_workspace_document(record)
    resident_record_domain.save_resident_record(record)
    return record


def adopt_generated_resident_title(
    resident_id: str,
    actor: str,
    title: str,
) -> bool:
    """Adopt a Lineage title while the exact Resident still has its generated name."""

    actor_id = canonical_actor_id(actor)
    next_title = str(title or "").strip()
    if not actor_id:
        raise ValueError("需要登录后同步 Resident 名称")
    if not next_title:
        raise ValueError("title required")
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident(resident_id)
        if not record:
            raise KeyError("resident not found")
        if not derived_resident_title_is_generated(record):
            return False
        _set_resident_title_locked(
            record,
            next_title,
            origin="lineage",
        )
    return True


def _rename_resident_title_record(resident_id: str, actor: str, title: str | None, *, description: str | None = None) -> dict:
    """Rename a Resident without changing its owners, workspace, or lineage."""
    actor_id = canonical_actor_id(actor)
    next_title = str(title or "").strip()
    if not actor_id:
        raise ValueError("需要登录后重命名 Resident")
    if title is not None and not next_title:
        raise ValueError("title required")
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident(resident_id)
        if not record:
            raise KeyError("resident not found")
        previous_title = str(record.get("title") or "")
        origin = str(record.get("title_origin") or "")
        title_changed = title is not None and (next_title != previous_title or origin != "custom")
        description_changed = description is not None and str(record.get("description") or "") != description
        if not title_changed and not description_changed:
            return record
        if title_changed and (record.get("family") or {}).get("role") == "facade":
            from ..family import storage as family_storage
            resident_catalog.get_catalog().state_store.database.write(
                lambda connection: family_storage.rename_facade(connection, resident_id, next_title)
            )
        if description_changed:
            record["description"] = description
        with resident_catalog.get_catalog().state_store.database.transaction():
            renamed = _set_resident_title_locked(
                record, next_title if title_changed else previous_title, origin="custom" if title_changed else origin)
            _stage_family_retitle(renamed, previous_title, actor_id)
        return renamed


def _stage_family_retitle(record, previous, actor):
    from .. import followup_tasks
    family_id = (record.get("family") or {}).get("family_id")
    title, rid = record.get("title"), record["resident_id"]
    if not family_id or not title or previous == title:
        return
    task = resident_catalog.get_catalog().state_store.database.write(lambda c: followup_tasks.stage(
        c, "retitle", [rid, record["updated_at"], title], resident_id=rid, previous=previous,
        title=title, actor=actor, family_id=family_id))
    followup_tasks.wake(task)


def rename_resident_identity(resident_id: str, actor: str, title: str) -> dict:
    """Rename Resident-owned state while the caller owns the graph transition."""

    return _rename_resident_title_record(resident_id, actor, title)


def move_resident_identities(
    source_id: str, target_id: str, resident_ids: list[str], actor: str,
    commit_graphs: Callable[[dict[str, dict[str, Any]], list[dict[str, Any]]], None],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Publish a batch membership transition and workspace intents in one transaction.

    The Lineage owner holds both graph scopes; this owner takes sorted Resident
    scopes and supplies exact new identity projections to the graph callback.
    """
    from .projection import _resident_lineage_node_projection
    from management_common.directory.move_store import DirectoryMoveStore
    from ..directory_relocation import relocate_nested, reconcile_dependencies
    from ..directory_owner import directory_metadata
    from uuid import uuid4
    mover = DirectoryMoveStore()
    with ExitStack() as stack:
        for resident_id in sorted(resident_ids):
            stack.enter_context(resident_record_domain.state_lock(resident_id, transactional=False))
        prepared = []
        for resident_id in sorted(resident_ids):
            record = copy.deepcopy(resident_record_domain.find_resident(resident_id))
            if not record or resident_lineage.lineage_id(record) != source_id:
                raise ValueError("Resident membership changed; refresh and retry")
            if resident_record_domain.lifecycle_operations().pending(resident_id):
                raise ValueError("Resident 生命周期操作正在完成，请稍后重试")
            previous_path = str(record.get("workspace_path") or "")
            transfer = resident_workspace_domain.prepare_resident_lineage_move(record, target_id, actor)
            resident_record_domain.set_resident_owned_workspace_binding(record)
            prepared.append((record, transfer, previous_path))

        staged = []
        try:
            for record, transfer, _previous_path in prepared:
                directory_operation = 'directory-move_' + uuid4().hex
                stack.enter_context(mover.operation_lock(directory_operation))
                directory_metadata(record.get('directory'), record['resident_id'])
                terminate = stack.enter_context(resident_lifecycle_domain.directory_move_execution_scope([record], actor=actor))
                mover.prepare(transfer['source'], transfer['target'], owner_id=record['resident_id'],
                              actor=actor,
                              terminate=terminate,
                              operation_id=directory_operation)
                transfer['directory_operation'] = directory_operation
                staged.append(directory_operation)
        except BaseException:
            for operation in reversed(staged):
                mover.abort(operation)
            raise

        def commit():
            from ..lineage.definition_scope import check_before_membership_write
            check_before_membership_write(resident_catalog.get_catalog().state_store, source_id)
            projections = {}
            operations = []
            for record, transfer, previous_path in prepared:
                resident_id = record["resident_id"]
                resident_catalog.get_catalog().state_store.database.write(lambda connection:
                    mover.commit(transfer['directory_operation'], connection=connection, update=relocate_nested))
                resident_record_domain.apply_resident_resource_identity(record)
                resident_record_domain.save_resident_record(record)
                projections[resident_id] = _resident_lineage_node_projection(record)
                operation_id = resident_workspace_domain.enqueue_resident_lineage_move(record, transfer, source_id, previous_path)
                operations.append({"resident_id": resident_id, "operation_id": operation_id})
            closed = (record for record, _, _ in prepared if record.get("intake_open") is False)
            closed_ids = [row["resident_id"] for row in readable_records(closed, actor)]
            commit_graphs(projections, operations)
            return operations, closed_ids

        try:
            result = resident_catalog.get_catalog().state_store.membership_transaction(commit)
        except BaseException:
            for operation in reversed(staged):
                mover.abort(operation)
            raise
        for operation in staged:
            mover.finish(operation, dependencies=reconcile_dependencies)
        return result


def update_resident(
    resident_id: str,
    actor: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    target = resident_record_domain.resolve_resident_runtime_target(
        resident_id,
        actor,
        require_visible=True,
    )

    directory_operation = None
    def commit() -> dict[str, Any]:
        previous_title = str(target.record.get("title") or "")
        result = resident_workspace_domain.update_resident_record(target.resident_id, payload, actor,
                                                                 directory_operation=directory_operation)
        next_title = str(result.get("title") or "")
        if next_title != previous_title:
            resident_lineage_host_port.commit_resident_title_projection(
                target.resident_id,
                next_title,
                actor,
            )
            _stage_family_retitle(result, previous_title, actor)
        canonical = dict(result)
        canonical["resident_id"] = target.resident_id
        return canonical

    graph_ids = [resident_lineage.lineage_id(target.record)]
    destination_lineage = str(payload.get("target_lineage_id") or "").strip()
    if destination_lineage:
        identity_contract.validate_id(destination_lineage, "lineage")
        graph_ids.append(destination_lineage)
    with invariant_locks.lineage_scopes(
        graph_ids, operation="resident.update",
    ), resident_record_domain.state_lock(resident_id, transactional=False):
        current = resident_record_domain.find_resident(target.resident_id)
        if not current or resident_lineage.lineage_id(current) != graph_ids[0]:
            raise ValueError("Resident membership changed; retry the update")
        if destination_lineage and destination_lineage != graph_ids[0]:
            from management_common.directory.move_store import DirectoryMoveStore
            from ..directory_relocation import relocate_nested, reconcile_dependencies
            from ..directory_owner import directory_metadata
            from uuid import uuid4
            directory_operation = 'directory-move_' + uuid4().hex
            source = resident_record_domain.resident_folder_path(current)
            target_folder = resident_lineage_host_port.lineage_folder(destination_lineage) / 'residents' / resident_id
            directory_metadata(current.get('directory'), resident_id)
            def update(connection, source, target):
                relocate_nested(connection, source, target)
                return commit()
            with resident_lifecycle_domain.directory_move_execution_scope([current], actor=actor) as terminate:
                _operation, result = DirectoryMoveStore().move(source, target_folder, owner_id=resident_id,
                    actor=actor, terminate=terminate,
                    database=resident_catalog.get_catalog().state_store.database, update=update,
                    dependencies=reconcile_dependencies, operation_id=directory_operation)
            return result
        return resident_catalog.get_catalog().state_store.transaction(commit)
