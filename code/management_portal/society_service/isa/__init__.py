"""SocietyService instruction handlers and its kernel.

SocietyService owns the Resident, conversation (except the inbox),
execution/queue, Lineage definition, shared state, run and reusable-module
instructions, plus the organization instructions other than Project ones.
"""
from __future__ import annotations

from typing import Any
from functools import wraps

from management_portal.hatg.kernel import InstructionKernel, Invocation, OwnerBinding

from . import blackboard, resource_creation, conversation, definition, execution, families, function_blocks, organization, residents, runs, shared_state, script_runs, templates, system_workflows
from .common import guard_definition_handler
from ..lineage.definition_scope import guard_source_scope


def _access_scope(handler):
    @wraps(handler)
    def scoped(inv):
        from management_portal.hatg.contracts import before_domain_mutation
        with before_domain_mutation():
            from ..resident.access_scope import instruction_scope
        with instruction_scope(inv):
            return handler(inv)
    return scoped


def _scoped_handler(name, handler):
    return _access_scope(guard_source_scope(name, guard_definition_handler(name, handler)))


def _handlers() -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for module in (resource_creation, residents, conversation, execution, definition, shared_state, blackboard, runs, families, function_blocks, organization, script_runs, templates, system_workflows):
        for name, handler in module.HANDLERS.items():
            if name in merged:
                raise RuntimeError(f"SocietyService 重复登记指令实现：{name}")
            merged[name] = _scoped_handler(name, handler)
    return merged


def _streams() -> dict[str, Any]:
    return {**conversation.STREAMS, **definition.STREAMS, **runs.STREAMS, **blackboard.STREAMS}


def record_scope(inv: Invocation) -> tuple[str, str]:
    lineage_id = str(inv.call.arguments.get("lineage_id") or "")
    if inv.declaration.target == "lineage_id" and lineage_id.startswith("lineage_"):
        return ("lineage", lineage_id)
    return ("caller", inv.caller)


def recover_projections(failures: list[dict[str, Any]], inv: Invocation) -> None:
    from management_portal.society_service.lineage import domain as lineage_domain

    lineage_domain.retry_lineage_projections(failures, inv.caller)


def authorization_arguments(declaration, arguments, context):
    """Derive targets from the domain, including targets nested in graph mutations."""
    if declaration.name in {"ApplyLineageChanges", "GetLineageChangesPreview"}:
        return definition.lineage_changes_permission_arguments(arguments)
    if declaration.name != "RunScript":
        return arguments
    from management_portal.society_service.script_runs.service import owning_lineage

    return {**arguments, "lineage_id": owning_lineage(arguments, context.caller)}


def recover_relay(inv: Invocation):
    """Only ordinary, immutable handoffs have a deterministic intake identity.

    Recovery, reassignment and stewardship decisions retain their own protocols.
    The owner verifies cancellation, the frozen target and its intake receipt.
    An absent intake receipt leaves the instruction unresolved.
    """
    if not inv.argument("member_id"):
        return None
    from ..relay_domain import reconcile_relay
    return reconcile_relay(inv.argument("resident_id"), inv.argument("message_id"),
                           inv.argument("member_id"), inv.caller)


def fork_result_visible(refs):
    from ..resident import catalog, record_domain
    record = record_domain.find_resident_for_admission(refs["resident_id"])
    return bool(record and catalog.registration_ready(record))


def binding() -> OwnerBinding:
    return OwnerBinding(
        owner="lineage",
        handlers=_handlers(),
        streams=_streams(),
        record_scope=record_scope,
        recover_projections=recover_projections,
        recover_interrupted={"RelayRequest": _access_scope(recover_relay),
                             "DeliverMessage": _access_scope(conversation.recover_prepared_delivery)},
        repeatable_capacity_reads=frozenset({"GetRelayContext", "GetMailbox"}),
        observed_outcomes=frozenset({"DeliverMessage", "ClearContext", "ForkResident",
                                     *blackboard.HANDLERS, *shared_state.HANDLERS}),
        verify_owner_result={"ForkResident": fork_result_visible},
        authorization_arguments=authorization_arguments,
    )


def authorize_script_instruction(declaration, arguments, context, *, instruction_id=""):
    from management_common.portal_operations import bound_operation, operation_requirement, standard_invocation
    from management_portal import permission_system
    from management_portal.hatg.contracts import InstructionError

    if declaration.name == "RunScript":
        operation = bound_operation(arguments)
        if operation:
            requirement = operation_requirement(operation, arguments)
            if not requirement or not permission_system.allows_roles(context.caller, [requirement]):
                raise PermissionError("当前身份缺少执行该运维操作的权限")
            if operation == "colab_session" and standard_invocation(arguments):
                return
    try:
        return permission_system.authorize_instruction(declaration, arguments, context, instruction_id=instruction_id)
    except InstructionError as error:
        if declaration.name != "GetScriptRun" or error.code not in {"instruction.forbidden", "instruction.not_found"}:
            raise
        from ..script_runs import store
        row = store.get(arguments["script_run_id"])
        if (row and row["lineage_id"] == arguments["lineage_id"] and row["caller_id"] == context.caller
                and bound_operation(row) == "colab_session" and standard_invocation(row)):
            requirement = operation_requirement("colab_session", row)
            if requirement and permission_system.allows_roles(context.caller, [requirement]):
                return
        raise


def build_kernel() -> InstructionKernel:
    from management_portal.hatg.store import ExecutionStore
    from management_portal.society_service.state_store import get_lineage_data_store

    return InstructionKernel(
        binding(),
        store=ExecutionStore(get_lineage_data_store().database),
        authorizer=authorize_script_instruction,
    )
