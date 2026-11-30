"""Test path classification from the Portal module map."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml


MODULE_MAP = Path(__file__).resolve().parents[1] / "architecture/modules.yaml"


@lru_cache(maxsize=1)
def test_module_patterns() -> tuple[tuple[str, str], ...]:
    mapping = yaml.safe_load(MODULE_MAP.read_text(encoding="utf-8"))
    return tuple((pattern, module) for pattern, module in mapping["test_module_paths"])
