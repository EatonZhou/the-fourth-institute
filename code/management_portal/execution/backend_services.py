"""The execution services ExecutionRuntime hands an invocation to.

``AgentSessionService`` runs ``agent_session`` invocations on the Backend of
the request's Provider (``AGENT_PROVIDERS``), through the Agent Harness;
``default_execution_services`` adds the ``chat_completion`` service.
"""

from __future__ import annotations

from dataclasses import replace
import logging
from typing import Any, Protocol

from .backend_contracts import Backend, BackendContext, BackendInvocation, BackendResult
from .chat.completion_service import ChatCompletionService
from .context.seed import prepare_backend_context_seed
from .contracts import ExecutionRecoveryDeferred
from .harness.core import AgentHarness, default_agent_harness
from .providers.catalog import AGENT_PROVIDERS

LOGGER = logging.getLogger(__name__)


class ExecutionServiceAdapter(Protocol):
    service_type: str

    def execute(
        self,
        invocation: BackendInvocation,
        context: BackendContext,
    ) -> BackendResult:
        ...

    def interrupt(
        self,
        *,
        provider: str,
        backend_session_id: str,
        turn_id: str,
        backend_route_id: str,
        runtime_options: dict[str, Any],
    ) -> bool:
        ...


class AgentSessionService:
    service_type = "agent_session"

    def __init__(
        self,
        providers: dict[str, Backend] | None = None,
        harness: AgentHarness | None = None,
    ) -> None:
        self.providers = providers or {
            definition.provider: definition.build_backend() for definition in AGENT_PROVIDERS.values()
        }
        self.harness = harness if harness is not None else default_agent_harness()

    def execute(
        self,
        invocation: BackendInvocation,
        context: BackendContext,
    ) -> BackendResult:
        try:
            provider = self.providers[invocation.request.provider]
        except KeyError as exc:
            raise ValueError(
                "unsupported Agent Backend Provider: "
                f"{invocation.request.provider}"
            ) from exc
        from .native.options import prepare_invocation
        capability_config = (invocation.request.runtime_options.get("runtime_settings") or {}).get("capability_config")
        invocation = prepare_invocation(invocation)
        # Native account/model settings have been consumed by the adapter. The
        # Resident's selections still belong to the Harness and turn assembly.
        if capability_config and invocation.request.metadata.get("resident_id"):
            options = dict(invocation.request.runtime_options)
            options["runtime_settings"] = {**options.get("runtime_settings", {}), "capability_config": capability_config}
            invocation = replace(invocation, request=replace(invocation.request, runtime_options=options))
        invocation = self.harness.prepare_invocation(invocation, provider)
        from .resident.mcp_projection import turn_projection

        @turn_projection()
        def execute_with_context_seed(
            prepared: BackendInvocation,
            backend_context: BackendContext,
        ) -> BackendResult:
            from .resident.capability_assembly import prepare, observe_delivery
            prepared = prepare(prepared, backend_context)
            prepared = prepare_backend_context_seed(provider, prepared)
            from .resident import tool_prompt as resident_tool_prompt
            prepared, tool_prompt_receipt = resident_tool_prompt.attach(prepared)
            from .input.variants import select_input_variant, input_variant_result
            prepared = select_input_variant(prepared, backend_context)
            if prepared.request.metadata.get("input_variants") is not None:
                backend_context.observe_invocation(prepared, [])
            def observe(**values: Any) -> None:
                # Delivery evidence never fails a turn: a completed reply would be lost.
                try:
                    observe_delivery(prepared, backend_context, **values)
                except Exception:  # noqa: BLE001
                    LOGGER.warning("Resident capability delivery of %s could not be observed",
                                   prepared.request.execution_id, exc_info=True)
            try:
                from .input.variant_trace import trace_invocation
                trace_invocation('adapter_send', prepared, backend_context)
                result = provider.execute(prepared, backend_context)
            except ExecutionRecoveryDeferred:
                # The turn goes on in a later attempt, which observes its delivery.
                raise
            except Exception:
                observe(completed=False)
                raise
            observe(completed=True, available_names=result.available_harness_tool_names)
            resident_tool_prompt.delivered(prepared, result, tool_prompt_receipt)
            return input_variant_result(prepared, backend_context, result)
        if not self.harness.should_run(invocation):
            return execute_with_context_seed(invocation, context)
        return self.harness.execute(
            provider=provider,
            invocation=invocation,
            context=context,
            execute=execute_with_context_seed,
        )

    def interrupt(
        self,
        *,
        provider: str,
        backend_session_id: str,
        turn_id: str,
        backend_route_id: str,
        runtime_options: dict[str, Any],
    ) -> bool:
        selected = self.providers.get(provider)
        if selected is None:
            return False
        return selected.interrupt(
            backend_session_id=backend_session_id,
            turn_id=turn_id,
            backend_route_id=backend_route_id,
            runtime_options=runtime_options,
        )


def default_execution_services(
    *,
    agent_harness: AgentHarness | None = None,
) -> dict[str, ExecutionServiceAdapter]:
    services: tuple[ExecutionServiceAdapter, ...] = (
        AgentSessionService(harness=agent_harness),
        ChatCompletionService(),
    )
    return {service.service_type: service for service in services}
