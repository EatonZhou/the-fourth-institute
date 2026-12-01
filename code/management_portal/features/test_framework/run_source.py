"""Prepare the committed source used by a formal local Test run."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

from management_common.code_environment import dependencies_directory
from management_common.directory.links import create_directory_link
from management_common.frontend_assets import prepare
from management_common.runtime_configuration import configuration


@dataclass(frozen=True)
class RunSource:
    root: Path
    files: tuple[str, ...] | None = None


def committed_source(code: Path) -> str | None:
    repo = code.parent
    if not (repo / ".git").exists():
        return None  # Standalone installs already have install-manifest source.
    return subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "--verify", "HEAD^{commit}"],
        text=True, timeout=15,
    ).strip()


def export_source(code: Path, commit: str, directory: Path) -> RunSource:
    """Export one commit without creating branches, worktrees or Git metadata."""
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit):
        raise ValueError("Test source must be a full Git commit ID")
    # A temporary stream keeps the archive out of memory and out of the export.
    with tempfile.TemporaryFile(dir=directory) as archive:
        subprocess.run(["git", "-C", str(code.parent), "archive", "--format=tar", commit],
                       stdout=archive, check=True, timeout=120)
        archive.seek(0)
        with tarfile.open(fileobj=archive) as tree:
            tree.extractall(directory, filter="data")
            prefix = f"{code.name}/"
            files = {name.removeprefix(prefix) for name in tree.getnames()
                     if name.startswith(prefix) and (directory / name).is_file()}

    source = directory / code.name
    generated = prepare(source)
    files.update(path.as_posix() for path in generated)
    dependencies = dependencies_directory(code)
    if dependencies.is_dir():
        create_directory_link(directory / dependencies.name, dependencies.resolve())
    for name in sorted(files):
        manifest = Path(name)
        if manifest.name != "package.json":
            continue
        installed = code / manifest.parent / "node_modules"
        if not installed.is_dir():
            continue
        for relative in (manifest, manifest.with_name("package-lock.json")):
            pinned, current = source / relative, code / relative
            if (pinned.is_file() != current.is_file()
                    or (pinned.is_file() and pinned.read_bytes() != current.read_bytes())):
                raise ValueError(f"Installed test dependencies differ from pinned input: {relative}")
        create_directory_link(source / manifest.parent / "node_modules", installed.resolve())
    return RunSource(source, tuple(sorted(files)))


@contextmanager
def prepared_source(code: Path, commit: str | None):
    commit = commit or committed_source(code)
    if commit is None:
        yield RunSource(code)
        return
    workspace = configuration().manifest.area("features") / "test-framework" / "workspace"
    workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix="regression-", dir=workspace) as directory:
        yield export_source(code, commit, Path(directory))
