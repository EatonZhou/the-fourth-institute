"""Shared test fixtures for harness auto policy."""

from __future__ import annotations
from pathlib import Path
from types import SimpleNamespace


def _invocation(
    *,
    binding_id: str = "binding-auto-policy",
    prompt: str = "continue",
    cwd: str = "",
    media_count: int = 0,
    media_sources: tuple[Path, ...] = (),
    tool_count: int = 0,
    is_new: bool = False,
    provider: str = "codex",
    reasoning_effort: str = "",
    capabilities: frozenset[str] | None = None,
) -> SimpleNamespace:
    request = SimpleNamespace(
        provider=provider,
        operation="turn",
        cwd=cwd,
        input_media=(
            tuple(SimpleNamespace(
                media_type="image",
                source_type="local_path",
                source=str(source),
            ) for source in media_sources)
            or tuple(object() for _ in range(media_count))
        ),
        runtime_options={
            **({"effort": reasoning_effort} if reasoning_effort else {}),
            "agent_harness": {"mode": "auto", "features": {}},
        },
        metadata={},
    )
    return SimpleNamespace(
        request=request,
        session=SimpleNamespace(
            binding_id=binding_id,
            is_new_backend_session=is_new,
        ),
        user_prompt=prompt,
        is_new_backend_session=is_new,
        harness_tools=tuple(object() for _ in range(tool_count)),
        # None: the Provider catalog speaks for ``provider``.
        harness_capabilities=capabilities,
    )
