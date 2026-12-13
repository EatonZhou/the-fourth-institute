"""Harness plan coordination and default assembly."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import replace
from typing import Any, Callable

from ..contracts import ExecutionControlSignal
from ..transport import ExecutionClaimOwnershipLost
from .capability_names import PORTAL_TOOLS as PORTAL_TOOLS
from .requirements import (
    adapter_capabilities as adapter_capabilities,
    invocation_capabilities as invocation_capabilities,
    feature_requirement,
    unmet_requirement,
)
from .contracts import (
    AGENT_HARNESS_RUNTIME_KEY as AGENT_HARNESS_RUNTIME_KEY,
    HARNESS_TIMING_BEFORE_TURN as HARNESS_TIMING_BEFORE_TURN,
    HARNESS_TIMING_AFTER_TOOL_BATCH as HARNESS_TIMING_AFTER_TOOL_BATCH,
    HARNESS_TIMING_BOTH as HARNESS_TIMING_BOTH,
    HARNESS_TIMINGS as HARNESS_TIMINGS,
    PORTAL_CONTROLLED_TOOL_RESULT_SOURCES as PORTAL_CONTROLLED_TOOL_RESULT_SOURCES,
    InvocationTransformResult as InvocationTransformResult,
    ContextWindowObservation as ContextWindowObservation,
    HarnessFeatureOutcome as HarnessFeatureOutcome,
    AgentLoopToolResult as AgentLoopToolResult,
    AgentLoopToolBatch as AgentLoopToolBatch,
    AgentLoopToolBatchTransform as AgentLoopToolBatchTransform,
    AgentLoopToolBatchProcessor as AgentLoopToolBatchProcessor,
    process_tool_result as process_tool_result,
    AgentLoopProviderEventProcessor as AgentLoopProviderEventProcessor,
    ProviderErrorRecoveryPolicy as ProviderErrorRecoveryPolicy,
    HarnessTool as HarnessTool,
    stable_json_result as stable_json_result,
    tool_call_scope as tool_call_scope,
    current_tool_call_id as current_tool_call_id,
    capabilities_of as capabilities_of,
    harness_feature_config as harness_feature_config,
    harness_feature_enabled as harness_feature_enabled,
    normalize_harness_timing as normalize_harness_timing,
    harness_timing_includes as harness_timing_includes,
    has_harness_tool as has_harness_tool,
    attach_harness_tools as attach_harness_tools,
    feature_supports_operation as feature_supports_operation,
    HarnessFeature as HarnessFeature,
    AdaptiveHarnessPolicy as AdaptiveHarnessPolicy,
)
from .features import (
    HarnessFeatureDefinition as HarnessFeatureDefinition,
    HARNESS_FEATURES as HARNESS_FEATURES,
    DEFAULT_ENABLED_AGENT_HARNESS_FEATURE_IDS as DEFAULT_ENABLED_AGENT_HARNESS_FEATURE_IDS,
)

LOGGER = logging.getLogger(__name__)


class AgentHarness:
    """Optional feature chain; only local optimization failures are fail-open.

    Lifecycle hooks must preserve cancellation and execution control. These
    control signals belong to the execution worker, not the feature fallback.
    """

    def __init__(
        self,
        features: tuple[HarnessFeature, ...] = (),
        *,
        default_enabled_feature_ids: frozenset[str] = frozenset(),
        adaptive_controller: AdaptiveHarnessPolicy | None = None,
    ) -> None:
        self._features: dict[str, HarnessFeature] = {}
        self._adaptive_controller = adaptive_controller
        self._adaptive_decisions: dict[str, tuple[dict[str, Any], Any]] = {}
        self._adaptive_decisions_lock = threading.RLock()
        self._default_enabled_feature_ids = frozenset(
            str(feature_id or "").strip()
            for feature_id in default_enabled_feature_ids
            if str(feature_id or "").strip()
        )
        for feature in features:
            self.register(feature)
        unknown_defaults = (
            self._default_enabled_feature_ids - self._features.keys()
        )
        if unknown_defaults:
            raise ValueError(
                "default AgentHarness features are not registered: "
                + ", ".join(sorted(unknown_defaults))
            )

    def register(self, feature: HarnessFeature) -> None:
        feature_id = str(getattr(feature, "feature_id", "") or "").strip()
        if not feature_id:
            raise ValueError("AgentHarness feature_id required")
        if feature_id in self._features:
            raise ValueError(f"duplicate AgentHarness feature: {feature_id}")
        self._features[feature_id] = feature

    def _config(self, invocation: Any) -> dict[str, Any]:
        request = getattr(invocation, "request", None)
        runtime_options = getattr(request, "runtime_options", None)
        runtime_options = runtime_options if isinstance(runtime_options, dict) else {}
        raw_config = runtime_options.get(AGENT_HARNESS_RUNTIME_KEY)
        if raw_config is None:
            config: dict[str, Any] = {"mode": "auto", "features": {}}
        elif isinstance(raw_config, dict):
            config = dict(raw_config)
            if "mode" not in config:
                raise ValueError("AgentHarness settings require mode")
        else:
            raise ValueError("AgentHarness settings must be an object")
        unknown_fields = set(config) - {"features", "mode"}
        if unknown_fields:
            raise ValueError(
                "AgentHarness settings contain unsupported fields: "
                + ", ".join(sorted(unknown_fields))
            )
        raw_features = config.get("features")
        features = dict(raw_features) if isinstance(raw_features, dict) else {}
        for feature_id in self._default_enabled_feature_ids:
            if feature_id not in features:
                features[feature_id] = {"enabled": True}
        config["features"] = features
        raw_mode = str(config.get("mode") or "").strip().casefold()
        if raw_mode not in {"auto", "manual"}:
            raise ValueError(f"unsupported AgentHarness mode: {raw_mode}")
        if raw_mode == "auto":
            # Existing settings may contain the former default. Only manual
            # mode opts in to overriding the provider's compaction threshold.
            features.pop("early_context_compaction", None)
        config["mode"] = raw_mode
        return config

    def unavailable_features(self, invocation: Any) -> dict[str, str]:
        """Registered features this invocation's Adapter cannot run, and why.

        A feature states the capabilities it needs; the Adapter states the
        capabilities it has.  The reason is ``requires_<capability>``.
        """

        capabilities = capabilities_of(invocation)
        unavailable: dict[str, str] = {}
        for feature_id, feature in self._features.items():
            reason = unmet_requirement(
                feature_requirement(feature),
                capabilities,
            )
            if reason:
                unavailable[feature_id] = reason
        return unavailable

    @staticmethod
    def _without_unavailable(
        config: dict[str, Any],
        unavailable: dict[str, str],
    ) -> dict[str, Any]:
        """Turn off the features the Adapter cannot run; keep the reason in the plan."""

        if not unavailable:
            return config
        raw_features = config.get("features")
        features = dict(raw_features) if isinstance(raw_features, dict) else {}
        for feature_id, reason in unavailable.items():
            feature_config = features.get(feature_id)
            if not isinstance(feature_config, dict):
                continue
            if (
                feature_config.get("enabled") is not True
                and "unavailable" not in feature_config
            ):
                continue
            features[feature_id] = {
                **feature_config,
                "enabled": False,
                "unavailable": reason,
            }
        return {**config, "features": features}

    @staticmethod
    def _saved_plan(invocation: Any) -> dict[str, Any] | None:
        """The plan an earlier attempt of this Execution ran, if it saved one."""

        checkpoint = getattr(invocation, "recovery_checkpoint", None)
        saved = (
            checkpoint.get("harness_plan")
            if isinstance(checkpoint, dict)
            else None
        )
        plan = saved.get("features") if isinstance(saved, dict) else None
        if not isinstance(plan, dict):
            return None
        return {
            str(feature_id): dict(feature_config)
            for feature_id, feature_config in plan.items()
            if isinstance(feature_config, dict)
        }

    @staticmethod
    def _replayed_plan(
        features: dict[str, Any],
        saved_plan: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """One Execution runs one plan: a recovered attempt repeats the saved one.

        A new decision could enable other features and change the prompt or
        the tools, although the Provider is asked to carry on the same turn.
        """

        if saved_plan is None:
            return features
        replayed: dict[str, Any] = {}
        for feature_id, feature_config in features.items():
            config = dict(feature_config) if isinstance(feature_config, dict) else {}
            config["enabled"] = False
            replayed[feature_id] = config
        for feature_id, feature_config in saved_plan.items():
            replayed[feature_id] = {**feature_config, "enabled": True}
        return replayed

    @staticmethod
    def _record_plan(
        context: Any,
        invocation: Any,
        config: dict[str, Any],
    ) -> None:
        """Save the enabled features with the Execution's recovery checkpoint."""

        record = getattr(context, "record_harness_plan", None)
        if not callable(record):
            return
        if AgentHarness._saved_plan(invocation) is not None:
            return
        raw_features = config.get("features")
        features = raw_features if isinstance(raw_features, dict) else {}
        try:
            record({
                "features": {
                    str(feature_id): {
                        key: value
                        for key, value in feature_config.items()
                        if not str(key).startswith("_")
                    }
                    for feature_id, feature_config in features.items()
                    if isinstance(feature_config, dict)
                    and feature_config.get("enabled") is True
                },
            })
        except (InterruptedError, ExecutionControlSignal):
            raise
        except Exception:
            # The checkpoint is an aid for recovery; the turn does not depend on it.
            LOGGER.warning("Harness plan was not saved with the recovery checkpoint", exc_info=True)
            return

    def _record_attempt_plan(
        self,
        context: Any,
        invocation: Any,
        config: dict[str, Any],
    ) -> None:
        """Record the first attempt's plan for later recovery."""

        checkpoint = getattr(invocation, "recovery_checkpoint", None)
        if not (isinstance(checkpoint, dict) and checkpoint.get("turn_id")):
            self._record_plan(context, invocation, config)

    @staticmethod
    def _with_capabilities(invocation: Any, provider: Any) -> Any:
        """Attach capabilities an Adapter object declares for itself.

        A Backend's capabilities normally come from the Provider catalog, and
        the invocation stays untouched.  An Adapter that declares its own set
        (a test double, or an Adapter not in the catalog) gets it attached,
        so the plan and every feature judge the Adapter that runs the turn.
        """

        declared = getattr(provider, "harness_capabilities", None)
        if declared is None or callable(declared):
            return invocation
        if (
            getattr(invocation, "harness_capabilities", None) is not None
            or not hasattr(invocation, "harness_capabilities")
        ):
            return invocation
        try:
            return replace(
                invocation,
                harness_capabilities=frozenset(str(item) for item in declared),
            )
        except (TypeError, ValueError):
            return invocation

    @staticmethod
    def _decision_key(invocation: Any) -> str:
        request = getattr(invocation, "request", None)
        return str(getattr(request, "execution_id", "") or "").strip()

    def _effective_config(
        self,
        invocation: Any,
    ) -> tuple[dict[str, Any], Any]:
        key = self._decision_key(invocation)
        if key:
            with self._adaptive_decisions_lock:
                cached = self._adaptive_decisions.get(key)
            if cached is not None:
                return cached
        config = self._config(invocation)
        unavailable = self.unavailable_features(invocation)
        if (
            self._adaptive_controller is None
            or config.get("mode") != "auto"
            or getattr(getattr(invocation, "request", None), "operation", "") != "turn"
        ):
            return self._without_unavailable(config, unavailable), None
        try:
            decision = self._adaptive_controller.resolve(
                invocation,
                config.get("features") or {},
            )
        except (InterruptedError, ExecutionControlSignal):
            raise
        except Exception:
            # Adaptive policy is optional. Its failure must not make the
            # underlying Provider execution depend on this optimization.
            LOGGER.warning("Adaptive Harness policy failed; the turn runs the manual plan", exc_info=True)
            saved_plan = self._saved_plan(invocation)
            return self._without_unavailable(
                {
                    **config,
                    "mode": "manual",
                    **(
                        {"features": self._replayed_plan({}, saved_plan)}
                        if saved_plan is not None
                        else {}
                    ),
                },
                unavailable,
            ), None
        effective = self._without_unavailable(
            {
                "mode": "manual",
                "features": self._replayed_plan(
                    dict(decision.features),
                    self._saved_plan(invocation),
                ),
            },
            unavailable,
        )
        # The decision and the plan that runs must name the same features.
        if isinstance(getattr(decision, "features", None), dict):
            decision.features.clear()
            decision.features.update(effective["features"])
            if isinstance(getattr(decision, "unavailable", None), dict):
                decision.unavailable.update({name: reason for name, reason in unavailable.items() if effective["features"].get(name, {}).get("unavailable")})
                decision.signals["unavailable_features"] = dict(decision.unavailable)
        if key:
            with self._adaptive_decisions_lock:
                self._adaptive_decisions[key] = (effective, decision)
        return effective, decision

    @staticmethod
    def _with_config(invocation: Any, config: dict[str, Any]) -> Any:
        request = getattr(invocation, "request", None)
        runtime_options = getattr(request, "runtime_options", None)
        if request is None or not isinstance(runtime_options, dict):
            return invocation
        options = dict(runtime_options)
        options[AGENT_HARNESS_RUNTIME_KEY] = config
        try:
            return replace(
                invocation,
                request=replace(request, runtime_options=options),
            )
        except (TypeError, ValueError):
            return invocation

    def should_run(self, invocation: Any) -> bool:
        request = getattr(invocation, "request", None)
        operation = str(getattr(request, "operation", "") or "")
        if not operation:
            return False
        config, decision = self._effective_config(invocation)
        raw_feature_configs = config.get("features")
        feature_configs = (
            raw_feature_configs
            if isinstance(raw_feature_configs, dict)
            else {}
        )
        return decision is not None or any(
            isinstance(feature_configs.get(feature_id), dict)
            and feature_configs[feature_id].get("enabled") is True
            and feature_supports_operation(feature, operation)
            for feature_id, feature in self._features.items()
        )

    def prepare_invocation(self, invocation: Any, provider: Any = None) -> Any:
        """Resolve this turn's plan and restore the session's Harness tools."""

        invocation = self._with_capabilities(invocation, provider)
        config, decision = self._effective_config(invocation)
        current = (
            self._with_config(invocation, config)
            if decision is not None
            else invocation
        )
        unavailable = self.unavailable_features(current)
        from .isa_tool import ResidentIsaTool

        current = ResidentIsaTool().prepare_invocation(current)
        for feature in self._features.values():
            if feature.feature_id in unavailable:
                continue
            prepare = getattr(feature, "prepare_invocation", None)
            if not callable(prepare):
                continue
            try:
                current = prepare(current)
            except (InterruptedError, ExecutionControlSignal):
                raise
            except Exception:
                LOGGER.warning("Harness feature %s could not prepare the invocation", feature.feature_id, exc_info=True)
                continue
        return current

    @staticmethod
    def _emit(context: Any, event_type: str, details: dict[str, Any]) -> None:
        try:
            context.emit(event_type, details)
        except ExecutionClaimOwnershipLost:
            if event_type != "agent_harness_completed":
                raise
        except Exception:
            # Harness telemetry is observational and must never make Portal depend
            # on the optional Harness path.
            LOGGER.warning("Harness event %s was not emitted", event_type, exc_info=True)
            return

    def execute(
        self,
        *,
        provider: Any,
        invocation: Any,
        context: Any,
        execute: Callable[[Any, Any], Any],
    ) -> Any:
        from .turn import HarnessTurn

        invocation = self._with_capabilities(invocation, provider)
        turn = HarnessTurn(provider=provider, invocation=invocation, context=context)
        config, adaptive_decision = self._effective_config(invocation)
        plan = turn.plan(
            self._features,
            config,
            decision=adaptive_decision,
            controller=self._adaptive_controller,
        )
        turn.run_before_turn(plan.before_turn)
        self._record_attempt_plan(context, invocation, config)
        turn.attach_tool_batches(plan.after_tool_batch)
        prepared_details, prepared_reports = turn.prepared_details()
        # This event deliberately precedes the provider call. A stalled or
        # cancelled provider must not erase evidence about which strategies
        # transformed the invocation that the provider actually received.
        self._emit(context, "agent_harness_prepared", prepared_details)
        observe_invocation = getattr(context, "observe_invocation", None)
        if callable(observe_invocation):
            observe_invocation(turn.invocation, prepared_reports)

        provider_started_ns = time.monotonic_ns()
        status = "completed"
        result: Any = None
        execution_error: BaseException | None = None
        try:
            result = execute(turn.invocation, context)
            return result
        except BaseException as exc:
            status = "failed"
            execution_error = exc
            raise
        finally:
            details = turn.completed_details(
                status=status,
                result=result,
                error=execution_error,
                provider_started_ns=provider_started_ns,
            )
            decision_key = self._decision_key(invocation)
            if decision_key:
                with self._adaptive_decisions_lock:
                    self._adaptive_decisions.pop(decision_key, None)
            self._emit(
                context,
                "agent_harness_completed",
                details,
            )


def default_agent_harness(
    *,
    state_root: Any = None,
    namespace: str = "",
) -> AgentHarness:
    from .auto_policy import AdaptiveHarnessController

    offloading = HARNESS_FEATURES["tool_output_offloading"].feature_class()(
        state_root=state_root, namespace=namespace,
    )
    features = []
    for name, definition in HARNESS_FEATURES.items():
        if name == "tool_output_offloading":
            feature = offloading
        elif name == "artifact_search_and_slice":
            feature = definition.feature_class()(offloading.artifact_store)
        else:
            feature = definition.feature_class()()
        features.append(feature)
    return AgentHarness(
        tuple(features),
        default_enabled_feature_ids=DEFAULT_ENABLED_AGENT_HARNESS_FEATURE_IDS,
        adaptive_controller=AdaptiveHarnessController(artifact_store=offloading.artifact_store),
    )
