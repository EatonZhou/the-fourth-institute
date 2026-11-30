"""Read feature declarations from the installation being inspected or packaged."""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from graphlib import TopologicalSorter
from pathlib import Path


@dataclass(frozen=True)
class Frontend:
    """The frontend section of a feature.py; every value is a relative name."""

    public_static: tuple[str, ...] = ()
    home_panels: tuple[str, ...] = ()
    named_modules: dict[str, str] = field(default_factory=dict)
    page_modules: dict[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class PortalFeature:
    key: str
    title: str
    contributions: dict[str, str] = field(default_factory=dict)
    related_types: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    presentation_feature: str = ''
    order: int = 0
    services: dict[str, dict] = field(default_factory=dict)
    frontend: Frontend = field(default_factory=Frontend)


def installed_features(root: Path) -> tuple[PortalFeature, ...]:
    """Inspect literal manifests without executing any code from a distribution candidate."""
    installed = {}
    for path in sorted(root.glob('*/feature.py')):
        statements = ast.parse(path.read_bytes(), filename=str(path)).body
        if (len(statements) != 1 or not isinstance(statements[0], ast.Assign)
                or len(statements[0].targets) != 1 or not isinstance(statements[0].targets[0], ast.Name)
                or statements[0].targets[0].id != 'FEATURE'):
            raise ValueError(f'{path}: expected one literal FEATURE declaration')
        declaration = ast.literal_eval(statements[0].value)
        frontend = Frontend(**declaration.pop("frontend", {}))
        feature = PortalFeature(**declaration, frontend=frontend)
        if feature.key != path.parent.name:
            raise ValueError(f'{path}: feature key {feature.key!r} differs from directory name')
        prefix = f'management_portal.features.{feature.key}.'
        for reference in feature.contributions.values():
            if not reference.startswith(prefix):
                raise ValueError(f'{path}: hook target outside feature: {reference}')
        installed[feature.key] = feature
    for feature in installed.values():
        missing = set(feature.requires) - installed.keys()
        if missing:
            raise ValueError(f'{feature.key} requires missing features: {sorted(missing)}')
    graph = TopologicalSorter({key: feature.requires for key, feature in installed.items()})
    graph.prepare()
    return tuple(sorted(installed.values(), key=lambda item: (item.order, item.key)))
