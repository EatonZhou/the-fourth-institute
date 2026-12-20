"""One Codex turn of an execution, and its recovery.

``CodexSession`` is the thread an execution works on and the app-server
that holds it.  ``CodexTurnRun`` runs a turn or native goal command on it,
follows its events and carries it on after a Worker handover, a lost
connection or a Provider failure.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Mapping, NoReturn

from management_portal.execution.turn_continuation import ProviderTurnEnded
from management_portal.execution.providers import codex_subagent_cards
from management_portal.execution.providers.codex_app_server_client import codex_token_usage_delta
from management_portal.execution.providers.codex_app_server_protocol import CodexAppServerError, CodexAppServerUnavailable, CodexCompactionInProgress, CodexRequestContextOverflow, CodexRemoteCompactOverflow, CodexThreadNotFound, CodexThreadWriterBusy, CodexTurnConnectionLost, CodexTurnContinuationRequired, CodexTurnInterrupted, CodexTurnRetryableFailure, CodexTurnResult, codex_final_agent_response, is_context_compaction_item, terminal_turn_error
from management_portal.execution.providers.codex_app_server_threads import codex_thread_execution_lock

from ...accounts.adapters import CodexAccountRoute
from ...backend_contracts import BackendContext, BackendInvocation, BackendResult, _live_context_usage
from .history_delivery import CodexHistoryDelivery
from ...context.seed import seed_reached_provider
from .recovery import CodexRecoveryBudget
from .rollout_history import CodexCompaction, read_completed_answer, read_codex_turn_error, read_codex_turn_input_recorded
from ...contracts import ExecutionControlSignal, ExecutionRecoveryDeferred, ExecutionRequest
from ...transport import ExecutionClaimOwnershipLost
from ...control_messages import report_harness_control

if TYPE_CHECKING:
    from .backend import CodexBackend

LOGGER = logging.getLogger(__name__)


def _history_timeout(error: Exception) -> bool:
    """Only transient reads of the existing thread, never a turn submission."""
    if isinstance(error, TimeoutError):
        return (str(error) == "Codex app-server thread/turns/list timed out"
                or str(error).startswith("Codex turn lookup timed out: "))
    return str(error) == (
        "Codex app-server request failed: failed to list thread history: "
        "thread-store internal error: failed to access thread history: "
        "pool timed out while waiting for an open connection"
    )


def codex_goal_command(options: Mapping[str, Any]) -> dict[str, Any]:
    """The native goal command a Codex turn carries (``runtime_options.goal``), or ``{}``."""

    goal = options.get("goal")
    return dict(goal) if isinstance(goal, dict) else {}


class _ExecutionQueueControl(dict):
    """Marks the polling source until Codex returns this item to its callback."""


@dataclass
class CodexSession:
    """The Codex thread one execution works on and the app-server that holds it."""

    invocation: BackendInvocation
    context: BackendContext
    route: CodexAccountRoute
    client: Any
    thread_id: str
    # The thread started with the session's system context as its developer instructions.
    system_context_bound_to_thread: bool
    context_window_tokens: Callable[[], int] = lambda: 0
    backend: Any = None

    @property
    def request(self) -> ExecutionRequest:
        return self.invocation.request

    def provider_cancelled(self) -> bool:
        # Planned detachment is separate from user cancellation. In-flight native
        # commands keep running and the next owner follows this exact turn.
        return self.context.is_cancelled() and not (self.request.operation == "turn" and self.context.is_handover())

    def available_harness_tool_names(self) -> frozenset[str]:
        """The Portal tools the thread offers; a new thread has this turn's tools."""

        names = set(self.invocation.available_harness_tool_names)
        if self.invocation.is_new_backend_session:
            names.update(
                str(tool.name or "").strip()
                for tool in self.invocation.harness_tools
                if bool(getattr(tool, "expose_schema", True))
                and str(tool.name or "").strip()
            )
        return frozenset(names)

    def history_delivery(
        self,
        references: Any,
        *,
        agent_id: str | None = None,
        store: Any = None,
        automatic: bool = False,
    ) -> CodexHistoryDelivery:
        request = self.request
        from ...harness.history import approximate_value_tokens
        return CodexHistoryDelivery(
            references=references, route_id=self.route.account_id,
            agent_id=agent_id or request.agent_id, actor=request.actor,
            execution_id=request.execution_id, store=store,
            automatic=automatic,
            input_tokens=approximate_value_tokens(self.invocation.user_prompt) if automatic else 0,
            send=lambda target, items: self.client.request(
                "thread/inject_items", {"threadId": target, "items": items},
                cancellation_requested=self.provider_cancelled,
            ),
        )


CODEX_TURN_OPTION_KEYS = (
    "model",
    "effort",
    "summary",
    "service_tier",
    "collaboration_mode",
    "permissions",
    "approval_policy",
    "approvals_reviewer",
)


class CodexTurnRun:
    """One Codex turn, or native goal command, of an execution and its recovery.

    The run keeps the recovery state of the execution's earlier attempts: the
    answer of a turn that completed, the accepted turn to follow again, or
    the continuation to send after the Provider lost the turn.  Every change
    of that state is checkpointed through the context.
    """

    def __init__(self, backend: CodexBackend, session: CodexSession, usage_scope: dict[str, Any]) -> None:
        self.backend = backend
        self.session = session
        self.usage_scope = usage_scope
        self.invocation = session.invocation
        self.context = session.context
        self.request = session.request
        self.options = self.request.runtime_options
        self.goal_command = codex_goal_command(self.options)
        self.event_processor = self.invocation.provider_event_processor
        self.turn_options = self._turn_options()
        self.dynamic_tool_handler = self.turn_options.get("dynamic_tool_handler")
        checkpointed = self.invocation.recovery_checkpoint.get("provider_recovery_state")
        self.provider_recovery_state = dict(checkpointed if isinstance(checkpointed, dict) else {})
        self.incomplete_child_turns = dict(self.provider_recovery_state.get("incomplete_child_turns") or {})
        self.cancelled_approval_turn = self.provider_recovery_state.get("cancelled_approval_turn")
        self.overflow_attempt = self.provider_recovery_state.get("overflow_attempt") or {}
        self.recovery_budget = CodexRecoveryBudget(self.provider_recovery_state)
        self.original_input_recorded = self.provider_recovery_state.get("original_input_recorded") is True
        self.reported_usage_events: set[str] = set()
        self.compaction_event_observed = False
        self.latest_token_usage: dict[str, Any] = {}
        self.accepted_turn_id = ""
        self.subagent_cards: Any = None
        self.previous_compaction: CodexCompaction | None = None
        self.history_delivery: CodexHistoryDelivery | None = None

    def _turn_options(self) -> dict[str, Any]:
        """What ``run_turn`` and ``resume_turn`` are given besides the prompt."""

        options = self.options
        sandbox, sandbox_policy = self.backend._sandbox_options(options)
        turn_options = {
            key: options[key]
            for key in CODEX_TURN_OPTION_KEYS
            if key in options and options[key] not in (None, "")
        }
        if sandbox:
            turn_options["sandbox"] = sandbox
        if sandbox_policy is not None:
            turn_options["sandbox_policy"] = sandbox_policy
        turn_options["cwd"] = self.request.cwd
        turn_options["config"] = self.backend._runtime_thread_config(
            self.request, backend_route_id=self.session.route.account_id, backend_session_id=self.session.thread_id,
            emit=getattr(self.context, "emit", None))
        portal_message_id = str(
            options.get("client_user_message_id") or ""
        )
        if portal_message_id:
            turn_options["client_user_message_id"] = portal_message_id
        dynamic_tool_handler = self.backend._harness_tool_dispatcher(
            self.invocation.harness_tools,
            self.invocation.tool_batch_processor,
        )
        if dynamic_tool_handler is not None:
            turn_options["dynamic_tool_handler"] = dynamic_tool_handler
        if self.event_processor is not None or self.context.has_turn_control_provider():
            turn_options["turn_control_provider"] = self.next_turn_control
            turn_options["turn_control_result_callback"] = self.record_turn_control_result
        return turn_options

    def next_turn_control(self) -> dict[str, Any] | None:
        external = self.context.next_turn_control()
        if external is not None:
            return _ExecutionQueueControl(external)
        if self.event_processor is not None:
            return self.event_processor.next_control()
        return None

    def record_turn_control_result(
        self,
        control: dict[str, Any],
        delivered: bool,
        error: str,
    ) -> None:
        if isinstance(control, _ExecutionQueueControl):
            self.context.record_turn_control_result(
                control,
                delivered,
                error,
            )
        elif self.event_processor is not None:
            self.event_processor.record_control_result(
                control,
                delivered,
                error,
            )
            if delivered:
                report_harness_control(self.context, control)

    def run(self) -> BackendResult:
        try:
            return self._run_with_recovery()
        finally:
            self._import_incomplete_child_turns()

    def _run_with_recovery(self) -> BackendResult:
        recovered = self._recovered_result()
        if recovered is not None:
            return recovered
        session = self.session
        self.usage_scope["reported"] = self.reported_usage_events
        self.subagent_cards = codex_subagent_cards.for_thread(session.thread_id)
        self.turn_options["turn_snapshot_transform"] = self.canonical_replay_turn
        self.turn_options["detach_requested"] = self.context.is_handover
        self.previous_compaction = self.backend._latest_compaction(session.route, session.thread_id)
        fork_history = self.request.metadata.get("fork_context_input") or {}
        if fork_history.get("segments"):
            seed_reached_provider(self.invocation)  # Validate the session of a recovered turn.
            self.history_delivery = session.history_delivery(
                fork_history["segments"], automatic=self.request.metadata.get("business_type") == "resident",
            )
        with self.backend._compaction_recorded_on_failure(
            context=self.context,
            route=session.route,
            thread_id=lambda: session.thread_id,
            previous_compaction=lambda: self.previous_compaction,
        ), codex_thread_execution_lock(
            f"{session.route.account_id}:{session.thread_id}",
            cancellation_requested=session.provider_cancelled,
        ):
            self.backend._write_execution_context(
                self.request, backend_route_id=session.route.account_id, backend_session_id=session.thread_id)
            if session.provider_cancelled():
                raise InterruptedError(
                    f"Codex execution cancelled before turn start for {session.thread_id}"
                )
            recovery_turn_id = str(
                self.invocation.recovery_checkpoint.get("turn_id") or ""
            )
            adoption = self.options.get("execution_continuation") or {}
            successor = str(adoption.get("successor_turn_id") or "")
            turn_id = recovery_turn_id or successor
            if successor:
                self.original_input_recorded = True
            # A pre-upgrade checkpoint may already prove this turn ended.
            previous = self.provider_recovery_state
            if (recovery_turn_id and previous.get("phase") == "ready_to_continue"
                    and previous.get("original_turn_id") == recovery_turn_id):
                delivery = previous.get("input_delivery")
                received = delivery == "continued" if delivery in {"continued", "resent"} else self.input_received(turn_id)
                raise ProviderTurnEnded(previous.get("reason") or "turn_interrupted", input_received=received)
            try:
                if self.goal_command:
                    result = self._run_goal(turn_id)
                else:
                    result = self._run_turn(turn_id)
            except CodexTurnContinuationRequired as exc:
                self.apply_continuation(exc)
        # A resumed provider turn can replay an older contextCompaction item.
        # That notification is useful as a hint to reconcile the durable
        # rollout, but it does not prove that this Execution created a new
        # compaction.  Compaction projection is secondary to an otherwise
        # completed user turn, so a stale replay must not replace the
        # Provider's successful result with a Portal system failure.  Explicit
        # compact operations keep their strict required=True checks.
        self.backend._record_new_compaction(
            context=self.context,
            route=session.route,
            thread_id=session.thread_id,
            previous_fingerprint=self._previous_compaction_fingerprint(),
            wait_seconds=1.0 if self.compaction_event_observed else 0.0,
            required=False,
        )
        return self._result(result)

    def _recovered_result(self) -> BackendResult | None:
        """The answer an earlier attempt checkpointed for the turn it was following."""

        recovered_terminal = (
            self.provider_recovery_state
            if self.provider_recovery_state.get("kind") == "completed_turn"
            else {}
        )
        recovered_turn_id = str(
            recovered_terminal.get("turn_id") or ""
        ).strip()
        checkpoint_turn_id = str(
            self.invocation.recovery_checkpoint.get("turn_id") or ""
        ).strip()
        if not recovered_turn_id or recovered_turn_id != checkpoint_turn_id:
            return None
        return BackendResult(
            output={
                "message": str(recovered_terminal.get("response") or "").strip(),
                "provider": self.backend.provider_id,
                "turn_id": recovered_turn_id,
            },
            backend_session_id=self.session.thread_id,
            backend_route_id=self.session.route.account_id,
            usage=dict(
                recovered_terminal.get("usage")
                if isinstance(recovered_terminal.get("usage"), dict)
                else {}
            ),
            available_harness_tool_names=self.session.available_harness_tool_names(),
        )

    def _result(self, result: Any) -> BackendResult:
        usage = (
            dict(result.token_usage)
            if isinstance(result.token_usage, dict)
            else {}
        )
        return BackendResult(
            output={
                "message": str(result.response or ""),
                "provider": self.backend.provider_id,
                "turn_id": str(result.turn_id or ""),
                **(
                    {"goal": dict(result.goal) if result.goal else None}
                    if self.goal_command
                    else {}
                ),
            },
            backend_session_id=str(result.thread_id or self.session.thread_id),
            backend_route_id=self.session.route.account_id,
            usage=usage,
            available_harness_tool_names=self.session.available_harness_tool_names(),
        )

    def _previous_compaction_fingerprint(self) -> str:
        return self.previous_compaction.fingerprint if self.previous_compaction is not None else ""

    def persist_recovery_state(self, state: Mapping[str, Any] | None) -> None:
        self.provider_recovery_state = dict(state or {})
        if self.incomplete_child_turns:
            self.provider_recovery_state["incomplete_child_turns"] = dict(self.incomplete_child_turns)
        else:
            self.provider_recovery_state.pop("incomplete_child_turns", None)
        if self.cancelled_approval_turn:
            self.provider_recovery_state["cancelled_approval_turn"] = self.cancelled_approval_turn
        if self.overflow_attempt:
            self.provider_recovery_state["overflow_attempt"] = self.overflow_attempt
        self.provider_recovery_state["recovery_budget"] = self.recovery_budget.snapshot()
        self.provider_recovery_state["original_input_recorded"] = self.original_input_recorded
        self.context.set_provider_recovery_state(self.provider_recovery_state)

    def reserve_recovery_attempt(self, reason: object) -> None:
        self.recovery_budget.reserve_retry(reason)
        self.persist_recovery_state(self.provider_recovery_state)

    def turn_started(self, turn_id: str) -> None:
        self.accepted_turn_id = turn_id
        self.recovery_budget.turn_started(turn_id)
        self.context.bind_input(
            provider=self.backend.provider_id,
            backend_session_id=self.session.thread_id,
            backend_route_id=self.session.route.account_id,
            turn_id=turn_id,
        )
        self.persist_recovery_state(self.provider_recovery_state)

    def observe_event(self, event: dict[str, Any]) -> None:
        """Observe one notification of the turn: usage, compaction, the Harness and AgentData."""

        try:
            self._observe_event(event)
        except ExecutionClaimOwnershipLost:
            raise
        except Exception:
            if event.get("method") == "subagent/event":
                scope = event["params"]
                child_params = scope["event"].get("params") or {}
                turn = child_params.get("turn") or {}
                turn_id = child_params.get("turnId") or turn.get("id") or scope.get("childTurnId")
                child_id = scope["traceKey"]
                native_item = child_params.get("item") or {}
                item_id = native_item.get("id") or child_params.get("itemId")
                key = f"{child_id}:{turn_id or item_id or ''}"
                if key not in self.incomplete_child_turns:
                    self.incomplete_child_turns[key] = {
                        "traceKey": child_id, "turn_id": turn_id, "item_id": item_id,
                        "parentToolUseId": scope.get("parentToolUseId"),
                        "ancestorTraceKeys": list(scope.get("ancestorTraceKeys") or []),
                    }
                    self.persist_recovery_state(self.provider_recovery_state)
            raise

    def _import_incomplete_child_turns(self) -> None:
        for key, scope in list(self.incomplete_child_turns.items()):
            child_id, turn_id = scope["traceKey"], scope["turn_id"]
            try:
                if turn_id:
                    turn = self.session.client.read_turn(child_id, turn_id)
                elif scope.get("item_id"):
                    turn = next((row for row in self.session.client.reads.iter_turns(child_id)
                                 if any(item.get("id") == scope["item_id"] for item in row.get("items") or [])), None)
                    turn_id = turn.get("id") if turn else None
                else:
                    continue
                if (not turn or turn.get("status") not in {"completed", "interrupted", "failed"}
                        or not isinstance(turn.get("items"), list)):
                    continue
                for item in turn["items"]:
                    event = {"method": "item/completed", "params": {
                        "threadId": child_id, "turnId": turn_id, "item": item,
                    }}
                    self.context.observe_provider_event(
                        {"method": "subagent/event", "params": {**scope, "agentId": child_id, "event": event}},
                        provider=self.backend.provider_id, backend_session_id=self.session.thread_id,
                        backend_route_id=self.session.route.account_id,
                    )
                del self.incomplete_child_turns[key]
                self.persist_recovery_state(self.provider_recovery_state)
            except ExecutionClaimOwnershipLost:
                raise
            except Exception:
                LOGGER.exception("Could not import native child turn %s", key)

    def _observe_event(self, event: dict[str, Any]) -> None:
        session = self.session
        if self.recovery_budget.observe(event):
            self.persist_recovery_state(self.provider_recovery_state)
        method = str(event.get("method") or "")
        params = event.get("params") if isinstance(event.get("params"), dict) else {}
        item = params.get("item") if isinstance(params.get("item"), dict) else {}
        if method == "thread/compacted" or (
            method == "item/completed" and is_context_compaction_item(item)
        ):
            self.compaction_event_observed = True
        turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
        turn_id = str(turn.get("id") or params.get("turnId") or "")
        if (turn_id and params.get("threadId") == session.thread_id
                and method == "item/completed" and item.get("type") == "userInputResponse"):
            decision = item.get("user_input") or {}
            if (decision.get("status") == "cancelled"
                    and decision.get("response") == {"decision": "cancel"}):
                self.cancelled_approval_turn = turn_id
                self.persist_recovery_state(self.provider_recovery_state)
        if turn_id:
            self.context.set_interrupt_target(
                session.thread_id,
                turn_id,
                session.route.account_id,
            )
        if self.event_processor is not None:
            try:
                self.event_processor.process_event(event)
            except ExecutionClaimOwnershipLost:
                raise
            except Exception:
                LOGGER.exception("Codex Harness event observation failed")
        if method == "thread/tokenUsage/updated":
            self._observe_token_usage(params)
        child_event = params.get("event") if method == "subagent/event" else None
        if isinstance(child_event, dict) and child_event.get("method") == "thread/tokenUsage/updated":
            self._observe_subagent_token_usage(params, child_event)
        # Persist the provider notification itself. Reconstructed snapshots
        # are display state, not another source of immutable reasoning.
        if not (item.get("type") == "reasoning" and event.get("origin") == "turn_snapshot"):
            self.context.observe_provider_event(event, provider=self.backend.provider_id,
                                                backend_session_id=session.thread_id,
                                                backend_route_id=session.route.account_id)
        for card_event in self.subagent_cards.observe(event):
            self.context.observe_provider_event(card_event, provider=self.backend.provider_id,
                                                backend_session_id=session.thread_id,
                                                backend_route_id=session.route.account_id)
        if method == "turn/completed" and not self.goal_command:
            self._checkpoint_completed_turn(params, turn_id)

    def _observe_token_usage(self, params: dict[str, Any]) -> None:
        if isinstance(params.get("tokenUsage"), dict):
            self.latest_token_usage = dict(params["tokenUsage"])
        usage_event_id, usage_delta = codex_token_usage_delta(
            params.get("tokenUsage")
        )
        if (
            usage_event_id
            and usage_event_id not in self.reported_usage_events
        ):
            self.context.emit(
                "token_usage_delta",
                {
                    "event_id": usage_event_id,
                    "usage": usage_delta,
                },
            )
            self.reported_usage_events.add(usage_event_id)
        live_usage, context_window = _live_context_usage(
            params.get("tokenUsage")
        )
        if live_usage or context_window:
            self.context.observe_context_usage(
                live_usage,
                context_window,
            )

    def _observe_subagent_token_usage(self, params: dict[str, Any], child_event: dict[str, Any]) -> None:
        # A subagent's requests run in its own thread: they are the
        # turn's usage too, though not the size of the turn's context.
        child_params = child_event.get("params") if isinstance(child_event.get("params"), dict) else {}
        child_event_id, child_delta = codex_token_usage_delta(child_params.get("tokenUsage"))
        child_event_id = f"{params.get('traceKey') or ''}:{child_event_id}" if child_event_id else ""
        if child_event_id and child_event_id not in self.reported_usage_events:
            self.context.emit("token_usage_delta", {"event_id": child_event_id, "usage": child_delta})
            self.reported_usage_events.add(child_event_id)

    def _checkpoint_completed_turn(self, params: dict[str, Any], turn_id: str) -> None:
        completed_turn = (
            params.get("turn")
            if isinstance(params.get("turn"), dict)
            else {}
        )
        completed_turn_id = str(
            completed_turn.get("id") or turn_id
        ).strip()
        if completed_turn_id and completed_turn.get("status") in {"interrupted", "failed"}:
            # Save the terminal fact before the follower raises or hands over.
            # A replacement worker must not reconnect to this ended turn.
            self.persist_recovery_state({
                "kind": "terminal_turn",
                "turn_id": completed_turn_id,
                "turn": {key: completed_turn[key] for key in ("id", "status", "error")
                         if key in completed_turn},
            })
            return
        response = codex_final_agent_response(completed_turn, [])
        if (
            completed_turn_id
            and str(completed_turn.get("status") or "")
            .strip()
            .casefold()
            == "completed"
            and response and not self.goal_command
        ):
            # The app-server can emit its terminal event and still
            # leave the transport request blocked. Persist the
            # provider result at the event boundary so a replacement
            # worker can finish without reopening the whole thread.
            self.persist_recovery_state({
                "kind": "completed_turn",
                "turn_id": completed_turn_id,
                "response": response,
                "usage": dict(self.latest_token_usage),
            })

    def canonical_replay_turn(self, turn: dict[str, Any]) -> dict[str, Any]:
        try:
            return self.backend._canonical_replay_turn(
                self.session.route.account_id, self.session.thread_id, turn,
            )
        except ExecutionRecoveryDeferred as exc:
            # A replacement worker must not replenish this wait budget.
            # Keep observing the accepted turn; never send a continuation
            # just because its durable message identities are unavailable.
            self.reserve_recovery_attempt(exc)
            raise

    def _first_turn_prompt(self) -> str:
        """The turn's own input: the system context leads it when the thread does not hold it."""

        invocation = self.invocation
        return (f"{invocation.system_context}\n\n{invocation.user_prompt}"
                if invocation.attach_system_context and not self.session.system_context_bound_to_thread
                else invocation.user_prompt)

    def input_received(self, turn_id: str) -> bool:
        if not self.original_input_recorded:
            rollout = self.backend.account_registry.find_thread_rollout(
                self.session.route.account_id, self.session.thread_id, include_archived=True,
            )
            recorded = read_codex_turn_input_recorded(rollout, turn_id, expected_prompt=self.invocation.user_prompt)
            if recorded is None:
                self.reserve_recovery_attempt("native input delivery is not yet verifiable")
                raise ExecutionRecoveryDeferred(
                    "Codex input delivery is not yet verifiable; original input retained",
                    retry_after_seconds=5,
                )
            self.original_input_recorded = recorded
        return self.original_input_recorded

    def apply_continuation(
        self,
        continuation: CodexTurnContinuationRequired,
    ) -> NoReturn:
        """Resolve the terminal error and report exact-turn delivery evidence."""

        if (continuation.turn_id and continuation.turn_id == self.cancelled_approval_turn
                and continuation.reason in {"provider_system_error", "turn_interrupted"}):
            raise InterruptedError("Codex turn ended after the user cancelled its approval") from continuation
        rollout_path = self.backend.account_registry.find_thread_rollout(
            self.session.route.account_id, continuation.thread_id, include_archived=True,
        )
        # systemError is a thread notification. It can wake the waiter before
        # Codex commits task_complete (including its actual error) to disk.
        # Check the exact task boundary *before* reading its error so a flush
        # between the reads cannot turn a compact overflow into a generic retry.
        waiting_for_terminal = (
            continuation.reason == "provider_system_error"
            and continuation.__cause__ is None
            and (isinstance(rollout_path, (str, Path))
                 or self.provider_recovery_state.get("kind") == "awaiting_terminal_error")
            and read_codex_turn_input_recorded(rollout_path, continuation.turn_id) is None
        )
        terminal_error = (
            read_codex_turn_error(rollout_path, continuation.turn_id)
            if isinstance(rollout_path, (str, Path)) else None
        )
        if terminal_error:
            failure = terminal_turn_error(continuation.thread_id, {
                "id": continuation.turn_id,
                "status": "failed",
                "error": terminal_error,
            })
            if isinstance(failure, CodexRemoteCompactOverflow):
                continuation = failure
            elif isinstance(failure, CodexTurnRetryableFailure):
                continuation = self.recover_provider_failure(failure)
            else:
                raise failure from continuation
        elif waiting_for_terminal:
            reason = "Waiting for Codex to commit the terminal result of the accepted turn"
            self.recovery_budget.reserve_retry(reason)
            self.persist_recovery_state({"kind": "awaiting_terminal_error", "turn_id": continuation.turn_id})
            raise ExecutionRecoveryDeferred(reason, retry_after_seconds=5)
        if isinstance(continuation, CodexRemoteCompactOverflow):
            self.recover_compact_overflow(continuation)
        raise ProviderTurnEnded(continuation.reason, input_received=self.input_received(continuation.turn_id)) from continuation

    def recover_compact_overflow(self, failure: CodexRemoteCompactOverflow) -> NoReturn:
        session = self.session
        if (not failure.turn_id or failure.thread_id != session.thread_id
                or self.options.get("review_target") or self.context.is_cancelled()):
            raise failure
        if session.client.active_turn_id(session.thread_id):
            self.reserve_recovery_attempt(failure)
            raise ExecutionRecoveryDeferred("Codex compact recovery waiting for an idle thread", retry_after_seconds=5)
        if self.history_delivery and self.history_delivery.automatic and not self.overflow_attempt:
            self.recover_import_overflow(failure, turn_id=failure.turn_id)
        received = self.input_received(failure.turn_id)
        if self.overflow_attempt:
            baseline = self.overflow_attempt["baseline"]
        else:
            _, window = _live_context_usage(self.latest_token_usage)
            if not window:
                window = self.backend.observe_context_window(invocation=self.invocation).tokens
            if window < 2:
                raise failure
            previous = self.backend._latest_compaction(session.route, session.thread_id)
            baseline = previous.fingerprint if previous else ""
            session.client.unload_for_compaction_config(session.thread_id, session.provider_cancelled)
            self.overflow_attempt = {"turn_id": failure.turn_id, "baseline": baseline}
            # A reclaim observes the committed replacement. It must never
            # launch a second compactor after an ambiguous transport outcome.
            self.persist_recovery_state({
                "kind": "terminal_turn", "turn_id": failure.turn_id,
                "turn": {"id": failure.turn_id, "status": "failed", "error": {"message": str(failure), "codexErrorInfo": "contextWindowExceeded"}},
            })
            # Native compact trims tool history to its configured model window.
            # Resume the same durable thread with a smaller budget only for
            # the compact operation. run_turn reloads its normal config.
            try:
                session.client.compact_thread(
                    session.thread_id,
                    config={**self.turn_options["config"], "model_context_window": window // 2,
                            "thread_unload_delay_secs": 0},
                    cancellation_requested=session.provider_cancelled,
                    **self.backend._compaction_wait_options(),
                )
            except CodexRemoteCompactOverflow:
                # The compact command on the original definitively failed.
                # Until a carry is checkpointed only scratch threads are being
                # written, so a reclaim can safely finish that preparation.
                self.overflow_attempt["preparing_staged"] = True
                self.persist_recovery_state(self.provider_recovery_state)
        if self.overflow_attempt.get("preparing_staged") and not self.overflow_attempt.get("carry"):
            current = self.backend._latest_compaction(session.route, session.thread_id)
            if (current.fingerprint if current else "") != baseline:
                raise RuntimeError("Original Codex checkpoint changed during scratch preparation")
            from .overflow_compaction import staged_compaction
            staged_compaction(self)
        replacement = self.backend._record_new_compaction(
            context=self.context, route=session.route, thread_id=session.thread_id,
            previous_fingerprint=baseline, wait_seconds=1.0, required=True,
        )
        if not replacement or not replacement.replacement_history:
            raise failure
        if proof := self.overflow_attempt.get("carry"):
            from .overflow_compaction import matches_carry
            if not matches_carry(replacement, proof):
                raise RuntimeError("Recovered Codex checkpoint differs from the verified provider result")
        self.previous_compaction = replacement
        session.client.unload_for_compaction_config(session.thread_id, session.provider_cancelled)
        raise ProviderTurnEnded(failure.reason, input_received=received) from failure

    def recover_import_overflow(self, failure, *, turn_id: str) -> NoReturn:
        from .overflow_compaction import compact_import_prefix

        delivery, session = self.history_delivery, self.session
        # Verify the latest full turn, including started/failed tools and steered
        # inputs. The new thread will contain the import and the original request
        # only, so even partial work on the rejected turn precludes a replay.
        received = self.input_received(turn_id) if turn_id else False
        if turn_id:
            turn = next(session.client.reads.iter_turns(session.thread_id), {})
            items = turn.get("items")
            if (turn.get("id") != turn_id or turn.get("status") != "failed"
                    or turn.get("itemsView") != "full" or not isinstance(items, list)
                    or any(item.get("type") not in {"userMessage", "contextCompaction"} for item in items)
                    or sum(item.get("type") == "userMessage" for item in items) > 1):
                raise RuntimeError(f"Cannot safely replay the rejected Codex import turn: {failure}") from failure
        _, window = _live_context_usage(self.latest_token_usage)
        try:
            window = window or session.context_window_tokens()
            delivery.compact_prefix(
                window, lambda prefix: compact_import_prefix(
                    session, self.backend, prefix, target_tokens=max(1, min(192 * 1024, window // 2))),
                attempt_id=turn_id or self.request.execution_id)
        except (ExecutionControlSignal, ExecutionClaimOwnershipLost, InterruptedError):
            raise
        except Exception as exc:
            raise RuntimeError(f"{failure}; prefix compaction failed: {exc}") from exc
        raise ProviderTurnEnded(
            "import_context_overflow", input_received=received,
            import_segments=delivery.remaining_references,
            rejected_session={"session_id": session.thread_id, "route": session.route.account_id},
            provider_reason=str(failure),
        ) from failure

    def _interrupted_result_or_raise(self, failure):
        session = self.session
        if (isinstance(failure, CodexTurnInterrupted) and not failure.provider_reason
                and failure.thread_id == session.thread_id and failure.turn_id
                and failure.turn_id != self.cancelled_approval_turn
                and not self.goal_command and not session.provider_cancelled()):
            path = self.backend.account_registry.find_thread_rollout(
                session.route.account_id, session.thread_id, include_archived=True,
            )
            if isinstance(path, (str, Path)):
                answer = read_completed_answer(Path(path), failure.turn_id)
                if answer:
                    usage = dict(self.latest_token_usage)
                    self.persist_recovery_state({"kind": "completed_turn", "turn_id": failure.turn_id,
                                                 "response": answer, "usage": usage})
                    return CodexTurnResult(session.thread_id, failure.turn_id, answer,
                                           {"id": failure.turn_id, "status": "completed"}, usage)
        raise self.recover_provider_failure(failure) from failure

    def recover_provider_failure(
        self,
        failure: CodexTurnInterrupted | CodexTurnRetryableFailure,
    ) -> CodexTurnContinuationRequired:
        """The continuation of a turn the Provider interrupted or failed, or raise."""

        if (isinstance(failure, CodexTurnInterrupted) and failure.turn_id
                and failure.turn_id == self.cancelled_approval_turn):
            raise InterruptedError("Codex turn interrupted by approval cancellation") from failure
        if self.session.provider_cancelled():
            raise InterruptedError(
                f"Codex execution cancelled for {self.session.thread_id}"
            ) from failure
        if self.provider_recovery_state.get("kind") != "terminal_turn":
            # Some transports report the terminal exception without delivering
            # a notification. Preserve that fact at the same recovery boundary.
            self.persist_recovery_state({
                "kind": "terminal_turn", "turn_id": failure.turn_id,
                "turn": {"id": failure.turn_id,
                         "status": "interrupted" if isinstance(failure, CodexTurnInterrupted) else "failed",
                         "error": {"message": str(failure), **({"codexErrorInfo": "serverOverloaded"}
                                   if isinstance(failure, CodexTurnRetryableFailure) else {})}},
            })
        policy = self.invocation.provider_error_recovery
        if policy is None or policy.max_continue_attempts < 1:
            raise failure
        return CodexTurnContinuationRequired(
            failure.thread_id or self.session.thread_id,
            failure.turn_id,
            "provider_system_error",
        )

    def resume_accepted_turn(self, turn_id: str) -> Any:
        """Follow the accepted turn again, reconnecting while app-server restarts."""

        session = self.session
        current_turn_id = str(turn_id or "").strip()
        if not current_turn_id:
            raise CodexAppServerUnavailable(
                "Codex accepted a turn but did not return its identity"
            )
        terminal = self.provider_recovery_state
        if terminal.get("kind") == "awaiting_terminal_error" and terminal.get("turn_id") == current_turn_id:
            raise CodexTurnContinuationRequired(session.thread_id, current_turn_id, "provider_system_error")
        if terminal.get("kind") == "terminal_turn" and terminal.get("turn_id") == current_turn_id:
            failure = terminal_turn_error(session.thread_id, terminal["turn"])
            if isinstance(failure, (CodexTurnInterrupted, CodexTurnRetryableFailure)):
                return self._interrupted_result_or_raise(failure)
            raise failure
        if session.provider_cancelled():
            raise InterruptedError(
                f"Codex execution cancelled while reconnecting {session.thread_id}"
            )
        try:
            return session.client.resume_turn(
                session.thread_id,
                current_turn_id,
                cwd=self.request.cwd,
                config=self.turn_options["config"],
                event_callback=self.observe_event,
                turn_started_callback=self.turn_started,
                turn_snapshot_transform=self.turn_options["turn_snapshot_transform"],
                detach_requested=self.context.is_handover,
                cancellation_requested=session.provider_cancelled,
                dynamic_tool_handler=self.dynamic_tool_handler,
                turn_control_provider=self.turn_options.get(
                    "turn_control_provider"
                ),
                turn_control_result_callback=self.turn_options.get(
                    "turn_control_result_callback"
                ),
                timeout_seconds=None,
            )
        except CodexThreadWriterBusy as exc:
            # A delay may let another turn become active. Keep the
            # accepted turn as the recovery target across claims.
            self.reserve_recovery_attempt(exc)
            raise ExecutionRecoveryDeferred(str(exc), retry_after_seconds=30) from exc
        except (CodexTurnInterrupted, CodexTurnRetryableFailure) as exc:
            return self._interrupted_result_or_raise(exc)
        except (CodexTurnConnectionLost, CodexAppServerUnavailable, TimeoutError) as exc:
            self.reserve_recovery_attempt(exc)
            raise ExecutionRecoveryDeferred(str(exc), retry_after_seconds=5) from exc
        except CodexAppServerError as exc:
            if not _history_timeout(exc):
                raise
            self.reserve_recovery_attempt(exc)
            raise ExecutionRecoveryDeferred(str(exc), retry_after_seconds=5) from exc

    def run_turn_recovering(
        self,
        prompt: str,
        *,
        images: list[str] | None = None,
        image_urls: list[str] | None = None,
    ) -> Any:
        """Run one turn; a turn app-server rejected or lost is deferred or followed again."""

        session = self.session
        try:
            return session.client.run_turn(
                session.thread_id,
                prompt,
                **({"review_target": self.options["review_target"]} if self.options.get("review_target") else {}),
                event_callback=self.observe_event,
                turn_started_callback=self.turn_started,
                images=images,
                image_urls=image_urls,
                image_detail=str(self.options.get("input_image_detail") or "").strip().casefold() or None,
                cancellation_requested=session.provider_cancelled,
                **({"history_initializer": self.history_delivery.initialize} if self.history_delivery else {}),
                **self.turn_options,
            )
        except CodexRequestContextOverflow as exc:
            if (not self.history_delivery or not self.history_delivery.automatic or self.accepted_turn_id
                    or self.options.get("review_target") or session.provider_cancelled()
                    or session.client.active_turn_id(session.thread_id)):
                raise
            self.recover_import_overflow(exc, turn_id="")
        except CodexCompactionInProgress as exc:
            self.persist_recovery_state({
                "kind": "thread_writer_busy",
                "thread_id": session.thread_id,
            })
            raise ExecutionRecoveryDeferred(
                str(exc),
                retry_after_seconds=exc.retry_after_seconds,
            ) from exc
        except CodexThreadWriterBusy as exc:
            # The Provider rejected this input before accepting a turn.
            # Reclaims must share the durable no-progress budget, otherwise
            # a writer that never releases its thread loops forever.
            self.reserve_recovery_attempt(exc)
            self.persist_recovery_state({
                "kind": "thread_writer_busy",
                "thread_id": session.thread_id,
            })
            raise ExecutionRecoveryDeferred(
                str(exc),
                retry_after_seconds=30,
            ) from exc
        except CodexTurnConnectionLost as exc:
            self.reserve_recovery_attempt(exc)
            return self.resume_accepted_turn(exc.turn_id)
        except (CodexTurnInterrupted, CodexTurnRetryableFailure) as exc:
            return self._interrupted_result_or_raise(exc)
        except (CodexAppServerError, TimeoutError) as exc:
            # turn_started has already persisted the exact accepted turn. A
            # later claim must follow that turn without submitting the input again.
            if not self.accepted_turn_id or not _history_timeout(exc):
                raise
            self.reserve_recovery_attempt(exc)
            raise ExecutionRecoveryDeferred(str(exc), retry_after_seconds=5) from exc

    def _run_goal(self, recovery_turn_id: str) -> Any:
        goal_command = self.goal_command
        goal_action = "observe" if recovery_turn_id or self.options.get("execution_continuation") else str(goal_command.get("action") or "")
        def replay_turn(turn_id: str, observe) -> None:
            from ..codex_app_server_protocol import TurnWaiter
            client = self.session.client
            waiter = TurnWaiter(thread_id=self.session.thread_id, turn_id=turn_id,
                                event_callback=observe, turn_snapshot_transform=self.canonical_replay_turn)
            self.turn_started(turn_id)
            terminal = client.follower.read_terminal_turn(waiter)
            if terminal and terminal.get("status") != "completed":
                raise terminal_turn_error(self.session.thread_id, terminal)
            successor = client.follower.read_successor(self.session.thread_id, turn_id)
            if successor:
                raise ProviderTurnEnded("provider_successor", input_received=True, successor_turn_id=successor["id"])
            active = client.active_turn_id(self.session.thread_id)
            if active and active != turn_id:
                raise ProviderTurnEnded("provider_successor", input_received=True, successor_turn_id=active)

        return self.session.client.run_goal(
            self.session.thread_id,
            action=goal_action, turn_id=recovery_turn_id, turn_started_callback=self.turn_started, replay_turn=replay_turn,
            objective=str(goal_command.get("objective") or ""),
            token_budget=(
                int(goal_command["token_budget"])
                if goal_command.get("token_budget") is not None
                else None
            ),
            cwd=self.request.cwd,
            config=self.turn_options["config"],
            dynamic_tool_handler=self.dynamic_tool_handler,
            event_callback=self.observe_event,
            cancellation_requested=self.session.provider_cancelled,
            detach_requested=self.context.is_handover,
        )

    def _run_turn(self, recovery_turn_id: str) -> Any:
        if recovery_turn_id:
            return self.resume_accepted_turn(recovery_turn_id)
        turn_prompt = self._first_turn_prompt()
        input_media = self.request.input_media
        turn_images = [item.source for item in input_media
                       if item.media_type == "image" and item.source_type == "local_path"]
        turn_image_urls = [item.source for item in input_media
                           if item.media_type == "image" and item.source_type == "url"]
        try:
            return self.run_turn_recovering(turn_prompt, images=turn_images, image_urls=turn_image_urls)
        except CodexThreadNotFound:
            if self.accepted_turn_id or self.history_delivery is None or not self._replace_lost_fork_thread():
                raise
            return self.run_turn_recovering(turn_prompt, images=turn_images, image_urls=turn_image_urls)

    def _replace_lost_fork_thread(self) -> bool:
        """Import the Fork window into a new thread when app-server lost the Fork child's.

        A Fork child's thread has no turn yet, so it exists only in the
        app-server's memory and a normal worker restart loses it.  The Fork
        window is immutable in PostgreSQL.  False when the lost thread
        already took input: it cannot be replaced.
        """

        from ...session.manager import SessionManager

        session = self.session
        sessions = SessionManager(agent_data=self.history_delivery.store)
        if sessions.has_accepted_input(self.invocation.session.binding_id, agent_id=self.request.agent_id):
            return False
        lost_thread_id = session.thread_id
        session.thread_id = self.backend._start_thread(
            session.client, self.request, self.context.is_cancelled, self.invocation.harness_tools,
            backend_route_id=session.route.account_id, emit=self.context.emit,
        )
        self.turn_options['config'] = self.backend._runtime_thread_config(
            self.request, backend_route_id=session.route.account_id, backend_session_id=session.thread_id, emit=self.context.emit)
        self.backend._write_execution_context(
            self.request, backend_route_id=session.route.account_id, backend_session_id=session.thread_id)
        sessions.replace_unaccepted_session(
            self.request, self.invocation.session, backend_session_id=session.thread_id,
            backend_route_id=session.route.account_id,
        )
        self.context.emit("fork_thread_replaced", {
            "provider": self.backend.provider_id, "lost_thread_id": lost_thread_id,
            "thread_id": session.thread_id,
        })
        return True
