"""Validate session replacement with the same adapter used for every Codex import."""
from ..providers.codex.history import response_items_from_segments as validate_codex_preservation

__all__ = ["validate_codex_preservation"]
