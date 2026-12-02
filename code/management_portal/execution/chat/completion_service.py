"""The ``chat_completion`` execution service: one stateless Model API request.

The request's messages, with Portal's and the business system prompt, go to
the Model API the request names, through its wire protocol's adapter
(``model_api_protocols``); a stop ends the wait at once.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from management_portal.execution.providers.ai_provider_registry import AIProviderRegistry, shared_ai_provider_registry

from ..backend_contracts import BackendContext, BackendInvocation, BackendResult
from ..harness.history import serialized_bytes


def _message_cost(message: dict) -> int:
    # A local estimate for providers without a tokenizer. Count the bytes of
    # structured blocks as sent, including any inline file or data URL.
    size = serialized_bytes(message)
    content = message.get("output") if message.get("type") == "function_call_output" else message.get("content")
    if isinstance(content, list):
        media_bytes = sum(serialized_bytes(part) for part in content
                          if part.get("type") not in {"text", "input_text", "output_text"})
    else:
        media_bytes = 0
    return 4 + media_bytes + (size - media_bytes + 2) // 3


def _budget_resident_chat(messages, prefix_count, history_settings, model_entry, parameters, turn_starts):
    # Keep the live prompt (including Harness additions), system instructions
    # and presets. The model's output allowance shares its context window.
    window = int(model_entry.get("context_window") or 32768)
    output = max(parameters.get("max_completion_tokens") or 0, parameters.get("max_tokens") or 0)
    fixed = [*messages[:prefix_count], messages[-1]]
    required = sum(map(_message_cost, fixed)) + output + 3
    if parameters.get("response_format"):
        required += _message_cost(parameters["response_format"])
    if required > window:
        raise ValueError(f"Model API input, required context and output allowance exceed the context window "
                         f"(estimated {required} tokens, limit {window}). Check the model's context window "
                         f"in AI Backend settings. Use a model with a larger window, or shorten the input or output allowance.")
    # Older settings can predate the validated minimum of 256.
    remaining = min(window - required, max(256, history_settings.get("max_tokens", 8000)))
    # A captured interaction can have several input/system blocks before the
    # reply, and commentary, calls and results before the final assistant text.
    # Cut only at the start of an interaction following a completed answer.
    starts = [prefix_count]
    if turn_starts:
        starts.extend(prefix_count + offset for offset in turn_starts if offset > 0)
    else:
        # Native replacement histories and older requests may lack Portal
        # input positions. Treat ambiguous consecutive inputs as one group.
        answered = False
        for index in range(prefix_count, len(messages) - 1):
            msg = messages[index]
            if answered and msg.get("role") in {"user", "system", "developer"}:
                starts.append(index)
                answered = False
            if (msg.get("role") == "assistant" and msg.get("phase") != "commentary"
                    and not msg.get("tool_calls") and msg.get("content") is not None):
                answered = True
    keep = len(messages) - 1
    for start in reversed(starts):
        cost = sum(_message_cost(msg) for msg in messages[start:keep])
        if cost > remaining:
            break
        remaining -= cost
        keep = start
    return [*messages[:prefix_count], *messages[keep:]]


def _until_cancelled(call: Callable[[], Any], cancelled: Callable[[], bool]) -> Any:
    """Wait for one blocking Provider request; a stop ends the wait at once.

    The request runs on in its own daemon thread until its response or its own
    timeout, and what it returns after the stop is dropped: the Provider may
    still bill that response, but the Resident stops now.
    """

    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["response"] = call()
        except BaseException as exc:  # noqa: BLE001 - handed to the waiting caller
            outcome["error"] = exc

    worker = threading.Thread(target=run, name="chat-completion-request", daemon=True)
    worker.start()
    while worker.is_alive():
        worker.join(0.25)
        if worker.is_alive() and cancelled():
            raise InterruptedError("execution was cancelled during provider call")
    if "error" in outcome:
        raise outcome["error"]
    return outcome["response"]


class ChatCompletionService:
    service_type = "chat_completion"

    def __init__(
        self,
        provider_registry: AIProviderRegistry | None = None,
    ) -> None:
        self.provider_registry = (
            provider_registry or shared_ai_provider_registry
        )

    def execute(
        self,
        invocation: BackendInvocation,
        context: BackendContext,
    ) -> BackendResult:
        from ..resident.capability_assembly import prepare
        invocation = prepare(invocation, context)
        from ..resident import tool_prompt as resident_tool_prompt
        invocation, tool_prompt_receipt = resident_tool_prompt.attach(invocation)
        from ..input.variants import select_input_variant, input_variant_result
        invocation = select_input_variant(invocation, context)
        if invocation.request.metadata.get("input_variants") is not None:
            context.observe_invocation(invocation, [])
        transport: dict[str, Any] = {}
        try:
            from ..input.variant_trace import trace_invocation
            trace_invocation('adapter_send', invocation, context)
            result = self._execute(invocation, context, transport)
            resident_tool_prompt.delivered(invocation, result, tool_prompt_receipt)
            return input_variant_result(invocation, context, result)
        except Exception as exc:
            if transport:
                existing = getattr(exc, "error_details", {})
                exc.error_details = {**(existing if isinstance(existing, dict) else {}), "provider_transport": transport}
            raise

    def _execute(
        self, invocation: BackendInvocation, context: BackendContext, transport: dict[str, Any],
    ) -> BackendResult:
        request = invocation.request
        if context.is_cancelled():
            raise InterruptedError("execution was cancelled before provider call")
        options = request.runtime_options
        provider_id = request.provider
        item = self.provider_registry.get(provider_id)
        raw_messages = options.get("messages")
        if raw_messages is not None and (
            not isinstance(raw_messages, list) or not all(isinstance(msg, dict) for msg in raw_messages)
        ):
            raise ValueError("Model API messages must be an ordered list of objects")
        messages = [dict(msg) for msg in raw_messages or []]
        if invocation.attach_system_context:
            messages.insert(
                0,
                {
                    "role": "system",
                    "content": invocation.system_context,
                },
            )
        business_system_prompt = str(options.get("system_prompt") or "").strip()
        if business_system_prompt:
            insert_at = 1 if invocation.attach_system_context else 0
            messages.insert(
                insert_at,
                {"role": "system", "content": business_system_prompt},
            )
        if messages and messages[-1].get("role") == "user":
            messages[-1]["content"] = invocation.user_prompt
        else:
            messages.append({"role": "user", "content": invocation.user_prompt})
        parameters = (
            dict(options.get("parameters"))
            if isinstance(options.get("parameters"), dict)
            else {}
        )
        from ..providers.model_api.api_protocols import protocol_adapter
        adapter = protocol_adapter(str(item.get("kind") or "openai_compatible_chat"))
        adapter.validate(parameters, require_questions=True)
        model = str(options.get("model") or item.get("default_model") or "").strip()
        if not model:
            raise ValueError(f"LLM provider model is missing: {provider_id}")
        if adapter.name == "openai_compatible_chat" and request.metadata.get("resident_id"):
            preset = (options.get("runtime_settings") or {}).get("prompt_context") or {}
            # Isolated inputs omit the preset and the history together.
            injected = int(invocation.attach_system_context) + bool(business_system_prompt)
            prefix_count = min(len(messages) - 1, injected + len(preset.get("messages", [])))
            messages = _budget_resident_chat(messages, prefix_count, preset.get("history") or {},
                                             AIProviderRegistry.model_entry(item, model), parameters,
                                             options.get("history_turn_starts"))
        result = adapter.execute(
            self.provider_registry, {**item, "id": provider_id}, model, messages, parameters,
            float(options.get("timeout_seconds") or 360), max(0, int(options.get("max_retries") or 0)),
            context.is_cancelled, transport.update, lambda call: _until_cancelled(call, context.is_cancelled),
        )
        return self._result(context, provider_id, model, result.response, result.content, transport,
                            structured=result.structured)

    def _result(self, context, provider_id, model, response, content, transport, *, structured=None):
        usage = (
            dict(response.get("usage"))
            if isinstance(response.get("usage"), dict)
            else {}
        )
        usage.update(
            {
                "api_id": provider_id,
                "model": str(model),
            }
        )
        context.emit(
            "provider_output",
            {"text": content, "final": True,
             "request_timing": {key: transport.get(key) for key in ("started_at", "finished_at")}},
        )
        return BackendResult(
            output={
                "message": content,
                "service_type": self.service_type,
                "provider": provider_id,
                "response": response,
                **({"structured": structured} if structured is not None else {}),
                **({"provider_transport": transport} if transport else {}),
            },
            usage=usage,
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
        return False
