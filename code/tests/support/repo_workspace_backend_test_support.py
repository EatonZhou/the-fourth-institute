"""Shared test fixtures for repo workspace backend."""

from __future__ import annotations
import subprocess
from pathlib import Path
from management_portal.resources import resource_identity_backend


def _git(path: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(path), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if proc.returncode:
        raise AssertionError(proc.stderr or proc.stdout)
    return proc.stdout.strip()


def _repo(tmp_path: Path, *, with_remote: bool = False) -> tuple[str, Path]:
    checkout = tmp_path / "sample"
    checkout.mkdir()
    _git(checkout, "init", "-q", "-b", "main")
    _git(checkout, "config", "user.name", "Portal Test")
    _git(checkout, "config", "user.email", "test-actor@example.com")
    (checkout / "src").mkdir()
    (checkout / "src" / "app.py").write_text(
        "def hello():\n    return 'hello'\n",
        encoding="utf-8",
    )
    (checkout / "src" / "theme.css").write_text(
        ":root {\n  color-scheme: light;\n}\n",
        encoding="utf-8",
    )
    (checkout / "README.md").write_text(
        "# Sample\n\nA repository workspace fixture.\n",
        encoding="utf-8",
    )
    _git(checkout, "add", ".")
    _git(checkout, "commit", "-qm", "Initial workspace")
    _git(checkout, "branch", "feature/navigation")
    if with_remote:
        remote = tmp_path / "remote.git"
        subprocess.run(
            ["git", "init", "--bare", "-q", str(remote)],
            check=True,
        )
        _git(checkout, "remote", "add", "origin", str(remote))
        _git(checkout, "push", "-qu", "origin", "main")
    record = resource_identity_backend.register_repo_checkout(
        checkout,
        project_ids=["Portal"],
    )
    return record["id"], checkout
