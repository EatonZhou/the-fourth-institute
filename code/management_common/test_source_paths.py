"""Repository paths shared by test collection, indexing and distribution."""
from __future__ import annotations

import configparser
from pathlib import Path


def tests_root(root: Path) -> Path:
    """The test tree selected by pytest's repository configuration."""
    config = configparser.ConfigParser(interpolation=None)
    config.read(root / "pytest.ini")
    entries = config.get("pytest", "testpaths", fallback="tests").split()
    if len(entries) != 1:
        raise ValueError("pytest testpaths must name one test tree")
    relative = Path(entries[0])
    if relative.is_absolute() or not relative.parts or ".." in relative.parts:
        raise ValueError("pytest testpaths must name a repository-relative test tree")
    return root / relative


def case_data_root(root: Path) -> Path:
    return tests_root(root) / "cases"
