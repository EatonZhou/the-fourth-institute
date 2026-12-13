"""Resolve staged and active native provider executables without starting services."""
from pathlib import Path
import sys

from management_common.code_environment import provider_entry

ROOT = Path(__file__).resolve().parents[3]


def venv_python(root: Path) -> Path:
    return root / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def selected_claude_sdk(package: Path) -> Path:
    from .claude_runtime import release_sdk
    return release_sdk(package, provider_entry("claude_runtime_current"))


def antigravity_binary(root: Path) -> Path:
    return root / ("agy.exe" if sys.platform == "win32" else "agy")
