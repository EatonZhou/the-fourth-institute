"""Construct Resident execution requests after caller and context admission."""
from __future__ import annotations

import copy
from typing import Any, Callable

from management_portal.execution import slash_commands
from management_portal.execution.contracts import ExecutionRequest, InputMedia
from management_portal.execution.providers.catalog import AGENT_PROVIDERS
from management_portal.execution.requests import build_agent_turn_request, build_chat_completion_request

from management_portal.execution.session.input_binding import input_binding_id

from . import backend as resident_backend
from . import conversation_stream as resident_conversation_stream
from . import domain_common as resident_domain_common
from . import execution_engine_domain as resident_execution_engine_domain
from . import execution_work as resident_execution_work
from . import lineage as resident_lineage
from . import runtime_domain as resident_runtime_domain


def build_model_api_request(
    record: dict[str, Any], job: dict[str, Any], *, scoped: bool, fresh_context: bool,
    system_instructions: Callable,
) -> ExecutionRequest:
    if job.get("input_media"):
        raise ValueError("provider_api Resident does not accept native input_media")
    from management_portal.execution.resident.configuration import normalize_backend_options
    settings = resident_runtime_domain.read_resident_runtime_settings(record)
    job["_assembly_runtime_settings"] = copy.deepcopy(settings)
    options = normalize_backend_options(settings.get("backend_options", {}), "provider_api")
    options.update(model=settings["model"], runtime_settings=copy.deepcopy(settings),
                   agent_harness=copy.deepcopy(settings.get("agent_harness") or {}))
    options["resident_assembly"] = {"settings_revision": resident_runtime_domain.resident_settings_revision(record, settings)}
    context = settings.get("prompt_context") or {}
    # Always send this input, even when preset context already has a user
    # message. Presets are context, never a replacement for the new input.
    prompt = str(job.get("raw_message") or "") if scoped else str(job.get("actual_sent_prompt") or job.get("message") or job.get("raw_message") or "")
    from .api_context import api_history
    turn_starts = []
    messages = [] if fresh_context else [
        *context.get("messages", []),
        *api_history(resident_domain_common.record_resident_id(record), str(job.get("user_message_id") or ""),
                     turn_starts=turn_starts),
    ]
    if turn_starts:
        options["history_turn_starts"] = turn_starts
    options["messages"] = [*messages, {"role": "user", "content": prompt}]
    from management_portal.execution.input.variant_trace import trace
    trace('request_builder', business_ref=job.get('business_ref', ''), role=resident_domain_common.record_resident_id(record),
          prompt=prompt, decision={'selected': 'full', 'reason': 'stateless_model_api'})
    return build_chat_completion_request(
        actor=resident_execution_work.request_actor(job), agent_id=resident_domain_common.record_resident_id(record),
        prompt=prompt,
        provider=resident_backend.execution_provider(record), correlation_id=str(job.get("execution_id") or ""),
        runtime_options=options,
        system_instructions=system_instructions(record, job),
        metadata={"resident_id": resident_domain_common.record_resident_id(record), "lineage_id": resident_lineage.lineage_id(record),
                  "execution_id": str(job.get("execution_id") or ""), "user_message_id": str(job.get("user_message_id") or "")},
    )


def build_native_turn_request(
    record: dict[str, Any], job: dict[str, Any], *, scoped: bool, fresh_context: bool,
    system_instructions: Callable,
) -> ExecutionRequest:
    resident_runtime_domain.resident_working_directory(record)
    record = resident_runtime_domain.reconcile_resident_codex_runtime_configuration(record)
    default_cwd = resident_runtime_domain.resident_working_directory(record)
    actor = resident_execution_work.request_actor(job)
    lineage_id = resident_lineage.lineage_id(record)
    if lineage_id:
        from . import hatg_credentials as resident_hatg_credentials

        credential_resident_id = resident_domain_common.record_resident_id(record)
        resident_hatg_credentials.ensure_resident_credential(
            credential_resident_id,
            lineage_id,
        )
    exact_resident_id = resident_domain_common.record_resident_id(record)
    backend = resident_execution_engine_domain.resident_execution_request_backend(record)
    definition = AGENT_PROVIDERS[backend]
    account = resident_backend.execution_account(record)
    backend_route_id = str(account.get("backend_route_id") or "")
    runtime_options = resident_execution_engine_domain.resident_execution_runtime_options(record, job)
    runtime_options["allow_backend_route_fallback"] = False
    if fresh_context:
        runtime_options["session_key"] = ""
    source_input = resident_conversation_stream.get_repository().message(exact_resident_id, str(job.get("user_message_id") or "")) or {}
    review_parts = [part for part in source_input.get("content_parts", []) if part.get("type") == "turn_review"]
    review_instructions = ""
    if review_parts:
        from management_common.provider.turn_artifacts import review_target

        if len(review_parts) != 1:
            raise ValueError("a review takes exactly one turn snapshot")
        source = resident_conversation_stream.get_repository().agent_data.operation_record(review_parts[0]["segment_id"])
        target = review_target(source, exact_resident_id)
        if definition.native_review:
            runtime_options["review_target"] = target
        else:
            # Without a native review mode the Resident reviews the snapshot in an ordinary turn.
            review_instructions = target["instructions"]
    goal_command = slash_commands.parse_goal_command(
        job.get("raw_message")
        or job.get("effective_message")
        or job.get("message")
        or ""
    )
    if definition.native_goals and goal_command and goal_command.get("action") != "get":
        runtime_options["goal"] = goal_command
    binding_id = resident_backend.execution_binding_id(record)
    input_media = tuple(
        InputMedia.from_payload(item)
        for item in (
            job.get("input_media")
            if isinstance(job.get("input_media"), list)
            else []
        )
    )
    variants = {}
    snapshot = (job.get('context_refs') or {}).get('verified_material_snapshot') or {}
    from management_common.feature_contributions import resident_input_variants
    canonical_prompt = str(job.get('raw_message') or '') if scoped else str(job.get('actual_sent_prompt') or job.get('message') or job.get('raw_message') or '')
    if input_media and not definition.native_image_input(backend_route_id):
        from .media_domain import with_image_references
        canonical_prompt = with_image_references(canonical_prompt, (image.source for image in input_media))
        if definition.image_input_transport != "path_reference":
            input_media = ()
    input_variants = resident_input_variants(snapshot, canonical_prompt)
    if input_variants is not None:
        variants = {'input_variants': input_variants}
    from management_portal.execution.input.variant_trace import trace
    trace('request_builder', business_ref=job.get('business_ref', '') or snapshot.get('business_ref', ''), role=exact_resident_id,
          prompt=str(job.get('raw_message') or job.get('message') or ''), spec=variants.get('input_variants'))
    cwd = str((job.get("filesystem_scope") or {}).get("cwd") or job.get("prompt_cwd") or default_cwd)
    session_reset = {}
    if definition.session_reset_key and not fresh_context and not job.get("fork_context_input"):
        session_reset = definition.runtime_adapter().prepare_session_reset(
            lambda: resident_backend.session_record(record), backend_route_id,
            runtime_options.get("runtime_settings") or {}, cwd=cwd,
        )
    return build_agent_turn_request(
        actor=actor,
        agent_id=exact_resident_id,
        prompt=canonical_prompt + (f"\n\n{review_instructions}" if review_instructions else ""),
        provider=backend,
        correlation_id=str(job.get("execution_id") or ""),
        cwd=cwd,
        permission_profile="owner",
        input_media=input_media,
        runtime_options=runtime_options,
        binding_id=input_binding_id(exact_resident_id, job["user_message_id"]) if fresh_context else binding_id,
        backend_route_id=backend_route_id,
        system_instructions=system_instructions(record, job),
        metadata={
            "business_type": "resident",
            "user_message_id": str(job.get("user_message_id") or ""),
            **variants,
            "resident_id": exact_resident_id,
            "lineage_id": lineage_id,
            "filesystem_scope": copy.deepcopy(job.get("filesystem_scope") or {}),
            "fork_context_input": copy.deepcopy(job.get("fork_context_input") or {}),
            **({definition.session_reset_key: session_reset} if session_reset else {}),
            "execution_id": str(job.get("execution_id") or ""),
            "project_id": str(record.get("project_id") or ""),

            "business_ref": str(job.get("business_ref") or snapshot.get("business_ref") or ""),
        },
    )
