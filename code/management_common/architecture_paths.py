"""Source ownership patterns shared by the Portal registry and Test catalog."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml


MODULE_MAP = Path(__file__).resolve().parents[1] / "architecture/modules.yaml"


@lru_cache(maxsize=1)
def _patterns() -> tuple[dict[str, tuple[str, ...]], tuple[tuple[str, str], ...]]:
    mapping = yaml.safe_load(MODULE_MAP.read_text(encoding="utf-8"))
    features = {feature["id"]: tuple(feature["python_modules"]) for feature in mapping["features"]}
    tests = tuple((pattern, module) for pattern, module in mapping["test_module_paths"])
    return features, tests


def feature_module_patterns(key: str) -> tuple[str, ...]:
    return _patterns()[0][key]


def test_module_patterns() -> tuple[tuple[str, str], ...]:
    return _patterns()[1]
