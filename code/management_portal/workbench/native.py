from __future__ import annotations

from management_common.feature_contributions import contribution

from contextlib import nullcontext
import logging
import time

from management_portal.society_service.resident import handoff as resident_handoff
from management_portal.workbench.integration.application_bindings import main_lineage, projection_application
from management_portal.society_service import SocietyServiceUnavailable
from management_portal.resources.errors import ResourceServiceUnavailable
from management_portal.hatg.contracts import InstructionError
from management_portal.permission_system.access.portal_access_control import is_active_user_or_resident

from . import binding_validation
from .binding_validation import workflow_definitions as workflow_definitions
from .errors import ProjectionError
from .personal_bindings import personal_scope, shared_bindings
from .service import bound_lineage_graph, get_service, members


def validate_native_bindings(app: dict, actor: str) -> dict:
    return binding_validation.validate_native_bindings(app, actor, read_graph=bound_lineage_graph)


def with_binding_status(app: dict, actor: str) -> dict:
    return binding_validation.with_binding_status(app, actor, read_graph=bound_lineage_graph)


def activation_report(app: dict, actor: str) -> dict:
    return binding_validation.activation_report(
        app, actor, read_graph=bound_lineage_graph, is_active=is_active_user_or_resident
    )


def resolve_role(app: dict, scope: str, actor: str) -> dict | None:
    app = {**app, 'bindings': shared_bindings(app['bindings'])}
    if sum(scope in binding.get("residents", {}) for binding in app["bindings"].values()) > 1:
        raise ProjectionError("projection.role_ambiguous", f"功能角色存在多个权威绑定：{scope}；请完成迁移", 409)
    for binding in app["bindings"].values():
        resident_id = binding.get("residents", {}).get(scope)
        if resident_id:
            graph = bound_lineage_graph(binding, actor)
            if resident_id not in members(graph):
                raise ProjectionError("projection.resident_unbound", f"Resident 未绑定：{scope} → {resident_id}；请在工作台设置中重新绑定", 409)
            return {"resident_id": resident_id, "lineage_id": binding["lineage_id"]}
    return None


def binding(name: str, options: dict, backend: str, *, create_role: bool = False) -> dict:
    if name == 'paper' and personal_scope(str(options.get('resident_scope') or '')):
        personal_lookup = contribution("workbench.personal_lookup")
        identity = personal_lookup(actor=options['actor'], scope=options['resident_scope']) if personal_lookup else {}
        if not identity and create_role:
            raise ProjectionError('paper.research_slot_required', '请显式新建个人研究会话', 409)
        return identity
    service = get_service()
    actor = options["actor"]
    app = projection_application(name, actor)
    scope = str(options.get("resident_scope") or "coordinator")
    known = resolve_role(app, scope, actor)
    if known:
        return known
    if not create_role:
        raise ProjectionError("projection.resident_unbound", f"业务功能尚未绑定 Resident：{scope}；请完成角色迁移", 409)
    if app.get("published_revision") != app.get("revision"):
        raise ProjectionError("projection.binding_draft", "页面绑定存在未发布修改；请先发布，再创建业务对话或执行实例", 409)
    app, resident_id = service.require_role(app, actor, scope, title=str(options.get("title") or scope),
        backend=backend, backend_route_id=str(options.get("backend_route_id") or ""),
        settings=options.get("runtime_settings") or options.get("runtime_options"))
    return {"resident_id": resident_id, "lineage_id": main_lineage(app)}


def execution_bindings(name: str, options: dict, backend: str) -> dict:
    definition = options.pop("workflow", None)
    create_role = options.pop("create_role", False)
    if not definition:
        raise ProjectionError("projection.workflow_unbound", "业务 AI 调用必须指定 Event / Effect 工作流", 409)
    from management_portal.society_service.workflow.lineage_workflows import WorkflowBindings
    cancelled = options.get("cancellation_requested") or (lambda: False)
    pending_instruction = ""
    identity = None
    while True:
        if cancelled():
            raise InterruptedError("业务调用已取消，未发送输入")
        try:
            with options.get("submission_guard", nullcontext)():
                if identity is None:
                    identity = binding(name, options, backend, create_role=create_role)
                workflow = WorkflowBindings().install(actor=options["actor"], **identity, **definition)
            if cancelled():
                raise InterruptedError("业务调用已取消，未发送输入")
            return {"resident_binding": identity, "workflow_binding": workflow}
        except (SocietyServiceUnavailable, ResourceServiceUnavailable):
            pass
        except InstructionError as error:
            if error.code != "instruction.in_progress":
                raise
            instruction_id = str(error.details.get("instruction_id") or "unknown")
            if instruction_id != pending_instruction:
                logging.getLogger(__name__).warning(
                    "Waiting for original workflow Instruction %s; scope=%s business_ref=%s",
                    instruction_id, options.get("resident_scope", ""), options.get("business_ref", ""),
                )
                pending_instruction = instruction_id
        time.sleep(1.0)


def submit(name: str, **options) -> dict:
    bindings = execution_bindings(name, options, options.get("backend", "codex"))
    return resident_handoff.submit_invocation(**options, **bindings)


def lookup(name: str, *, actor: str, resident_scope: str) -> dict:
    if name == 'paper' and personal_scope(resident_scope):
        personal_lookup = contribution("workbench.personal_lookup")
        return personal_lookup(actor=actor, scope=resident_scope) if personal_lookup else {}
    if name == "paper":
        # Session reads need one current role, not the settings page's complete
        # binding diagnostics. resolve_role still checks ambiguity, current permissions
        # and live membership on every read, with no cached authorization.
        app = get_service().builtin_application(name, actor)
        main_lineage(app)
    else:
        app = projection_application(name, actor)
    return resolve_role(app, resident_scope, actor) or {}


def ensure(name: str, *, create_role: bool = False, **options) -> dict:
    if name == 'paper' and personal_scope(options['resident_scope']):
        return binding(name, options, options.get('backend', 'codex'), create_role=create_role)
    identity = resident_handoff.ensure_invocation_resident(**options, resident_binding=binding(name, options, options.get("backend", "codex"), create_role=create_role))
    metadata = dict(options.get('metadata') or {})
    if create_role and metadata.get('resource_id'):
        app = get_service().builtin_application(name, options['actor'])
        metadata['workbench_id'] = app['workbench_id']
        metadata['workbench_role'] = options['resident_scope']
        resident_handoff.invocation_associations().put(
            options['actor'], resident_handoff.INVOCATION_ASSOCIATION_NAMESPACE,
            options['resident_scope'], {**identity, 'metadata': metadata})
    return identity


def turn(name: str, **options) -> dict:
    from ..society_service.workflow.paper_summary import current, ROLE, SummarySubmissionDenied
    summary = current()
    if summary is not None:
        if (name != "paper" or options["actor"] != summary.actor or options.get("resident_scope") != ROLE
                or options.get("business_ref") != summary.job_id or options.get("cwd")):
            raise SummarySubmissionDenied("Paper summary request does not match its admitted task")
        options.pop("workflow")
        try:
            summary.state()
            workflow, _ = summary.workflow()
        except PermissionError as exc:
            raise SummarySubmissionDenied(str(exc)) from exc
        bindings = {"workflow_binding": workflow,
                    "resident_binding": {key: workflow[key] for key in ("resident_id", "lineage_id")}}
    else:
        bindings = execution_bindings(name, options, options.get("provider", "codex"))
    return resident_handoff.run_resident_turn(**options, **bindings)


def completion(name: str, **options) -> dict:
    bindings = execution_bindings(name, options, "provider_api")
    return resident_handoff.run_resident_completion(**options, **bindings)


def resolve_discussion(*, actor: str, surface: str, resident_scope: str,
                       create: bool, **options) -> dict | None:
    from .store import builtins

    if surface not in builtins():
        return None
    if create:
        return ensure(surface, actor=actor, resident_scope=resident_scope, create_role=True, **options)
    return lookup(surface, actor=actor, resident_scope=resident_scope)
