"""Per-case filesystem for tests that create Git repositories."""

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


@pytest.fixture(name="tmp_path")
def repo_case_path(tmp_path: Path):
    """Clean Git data even when pytest retains a failed case or uses --basetemp."""
    with TemporaryDirectory(dir=tmp_path) as directory:
        yield Path(directory)
