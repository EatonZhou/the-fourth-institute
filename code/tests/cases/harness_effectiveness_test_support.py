"""Shared test fixtures for harness effectiveness."""

from types import SimpleNamespace


def _decision(execution_id: str) -> SimpleNamespace:
    features = {
        "inline_media_history": {"enabled": True},
        "native_tool_loop_governor": {"enabled": False},
    }
    return SimpleNamespace(
        execution_id=execution_id,
        scope="v1:dev:codex:binding",
        provider="codex",
        signals={
            "policy_variant": "champion",
            "current_media_count": 1,
            "current_media_large_image_count": 1,
        },
        features=features,
        report=lambda: {
            "enabled_feature_ids": ["inline_media_history"],
        },
    )
