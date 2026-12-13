"""Built-in features and their default selection metadata."""
from dataclasses import dataclass
from functools import cache


@cache
def _feature_types() -> dict[tuple[str, str], type]:
    """Load concrete plugins only when planning or constructing a Harness."""
    from .artifact_search import ArtifactSearchAndSliceFeature
    from .early_compaction import EarlyContextCompactionFeature
    from .inline_media import InlineMediaHistoryFeature
    from .jev import JevDecisionToolFeature
    from .native_loop import NativeToolLoopGovernorFeature
    from .provider_error_continue import ProviderErrorContinueFeature
    from .read_dedup import HashAwareReadDedupFeature
    from .tool_granularity import ToolCallGranularityFeature
    from .tool_output_offloading import ToolOutputOffloadingFeature
    from .unified_resource_recall import UnifiedResourceRecallFeature

    classes = (
        ToolCallGranularityFeature,
        UnifiedResourceRecallFeature,
        NativeToolLoopGovernorFeature,
        ProviderErrorContinueFeature,
        EarlyContextCompactionFeature,
        HashAwareReadDedupFeature,
        ToolOutputOffloadingFeature,
        ArtifactSearchAndSliceFeature,
        InlineMediaHistoryFeature,
        JevDecisionToolFeature,
    )
    return {(cls.__module__.rsplit(".", 1)[-1], cls.__name__): cls for cls in classes}


@dataclass(frozen=True)
class HarnessFeatureDefinition:
    module: str
    class_name: str
    enabled: bool
    parameters: frozenset[str]
    rewrites_model_input: bool
    adaptive: bool = True

    def feature_class(self) -> type:
        return _feature_types()[self.module, self.class_name]


HARNESS_FEATURES = {
    'tool_call_granularity': HarnessFeatureDefinition(
        module='tool_granularity',
        class_name='ToolCallGranularityFeature',
        enabled=False,
        parameters=frozenset(),
        rewrites_model_input=True,
    ),
    'unified_resource_recall': HarnessFeatureDefinition(
        module='unified_resource_recall',
        class_name='UnifiedResourceRecallFeature',
        enabled=True,
        parameters=frozenset({'max_resource_bytes'}),
        rewrites_model_input=True,
    ),
    'native_tool_loop_governor': HarnessFeatureDefinition(
        module='native_loop',
        class_name='NativeToolLoopGovernorFeature',
        enabled=True,
        parameters=frozenset({'max_checkpoints', 'large_output_bytes', 'checkpoint_interval', 'duplicate_read_threshold'}),
        rewrites_model_input=False,
    ),
    'provider_error_continue': HarnessFeatureDefinition(
        module='provider_error_continue',
        class_name='ProviderErrorContinueFeature',
        enabled=True,
        parameters=frozenset(),
        rewrites_model_input=False,
    ),
    'early_context_compaction': HarnessFeatureDefinition(
        module='early_compaction',
        class_name='EarlyContextCompactionFeature',
        enabled=False,
        parameters=frozenset(),
        rewrites_model_input=False,
    ),
    'hash_aware_read_dedup': HarnessFeatureDefinition(
        module='read_dedup',
        class_name='HashAwareReadDedupFeature',
        enabled=True,
        parameters=frozenset({'min_output_tokens'}),
        rewrites_model_input=True,
    ),
    'tool_output_offloading': HarnessFeatureDefinition(
        module='tool_output_offloading',
        class_name='ToolOutputOffloadingFeature',
        enabled=True,
        parameters=frozenset({'preview_chars', 'offload_trigger_bytes', 'max_outputs_per_turn'}),
        rewrites_model_input=True,
    ),
    'artifact_search_and_slice': HarnessFeatureDefinition(
        module='artifact_search',
        class_name='ArtifactSearchAndSliceFeature',
        enabled=True,
        parameters=frozenset(),
        rewrites_model_input=False,
    ),
    'inline_media_history': HarnessFeatureDefinition(
        module='inline_media',
        class_name='InlineMediaHistoryFeature',
        enabled=True,
        parameters=frozenset({'trigger_inline_media_bytes', 'keep_recent_images', 'max_inline_media_bytes'}),
        rewrites_model_input=True,
    ),
    'jev_decision_tool': HarnessFeatureDefinition(
        module='jev',
        class_name='JevDecisionToolFeature',
        enabled=True,
        parameters=frozenset(),
        rewrites_model_input=False,
        adaptive=False,
    ),
}
DEFAULT_ENABLED_AGENT_HARNESS_FEATURE_IDS = frozenset(
    name for name, definition in HARNESS_FEATURES.items() if definition.enabled
)
