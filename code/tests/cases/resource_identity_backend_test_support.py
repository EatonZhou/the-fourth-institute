"""Shared test fixtures for resource identity backend."""

from __future__ import annotations
import subprocess
from pathlib import Path


def _git(path: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(path), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _make_repo(path: Path, origin: str, *, upstream: str = "") -> str:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    _git(path, "config", "user.name", "TFI Portal Test")
    _git(path, "config", "user.email", "tfi-test@example.invalid")
    (path / "README.md").write_text(f"# {path.name}\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-q", "-m", "initial")
    _git(path, "remote", "add", "origin", origin)
    if upstream:
        _git(path, "remote", "add", "upstream", upstream)
    return _git(path, "rev-parse", "HEAD")
