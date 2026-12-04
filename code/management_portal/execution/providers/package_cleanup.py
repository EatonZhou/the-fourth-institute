"""Collect superseded Portal-owned runtime packages under the installation lock."""
from itertools import chain
import json
import os
from pathlib import Path
import re
import shutil
import sys

from management_common.instance.manifest import load


_PACKAGE = re.compile(
    r"(antigravity(?:-cli)?|claude-agent-sdk|claude-app-server|claude-provider|codex-cli|"
    r"dsh-runtime|kimi-code|opencode)-[0-9]+\.[0-9]+\.[0-9]+[A-Za-z0-9.+-]*"
)


def _process_paths():
    """Same-user runtime references, including interpreters launched through a venv."""
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            command = (proc / "cmdline").read_bytes()
            yield os.fsdecode(command)
            try:
                executable = os.readlink(proc / "exe")
            except PermissionError:
                # These host session services deny ptrace even to the same uid.
                program = command.split(b"\0", 1)[0]
                if program in {b"/usr/lib/systemd/systemd", b"(sd-pam)", b"/usr/bin/gpg-agent"} or program.startswith(b"sshd: "):
                    continue
                raise
            yield executable
            yield os.readlink(proc / "cwd")
            for name in ("environ", "maps"):
                content = (proc / name).read_bytes()
                if b"/providers/" in content:
                    yield os.fsdecode(content)
            for fd in (proc / "fd").iterdir():
                try:
                    yield os.readlink(fd)
                except FileNotFoundError:
                    continue
        except (FileNotFoundError, ProcessLookupError):
            continue


def candidates(directory, references):
    groups = {}
    for package in directory.iterdir():
        match = _PACKAGE.fullmatch(package.name)
        if match and not package.is_symlink() and package.is_dir():
            groups.setdefault(match[1], []).append(package)
    packages = {package for group in groups.values() for package in group}
    keep = set()
    # Match the entire package name; a reference to edition -13 does not pin -1.
    pattern = re.compile(r"(?<![\w.+-])(" + "|".join(re.escape(p.name) for p in packages) +
                         r")(?![\w.+-])") if packages else None
    if not pattern:
        return []
    for reference in references:
        keep.update(directory / name for name in pattern.findall(reference))
    for group in groups.values():
        group.sort(key=lambda p: (p.stat().st_mtime_ns, p.name))
        # Retain a fallback for every selected version during rolling upgrades.
        keep.add(group[-1])
        for index, package in enumerate(group[1:]):
            if package in keep:
                keep.add(group[index])
    for package in keep.copy():
        sdk = package / "SDK_DIRECTORY"
        if sdk.is_file():
            keep.add(directory / sdk.read_text().strip())
    return sorted(packages - keep)


def prune(directory, state_dir, state, *, apply):
    from management_common.code_environment import provider_directory
    instance = load()
    if sys.platform != "linux" or directory.resolve() != provider_directory(instance).resolve():
        return {"skipped": "runtime reference inspection unavailable"}
    if any(p.parent != instance.root for p in instance.root.parent.glob("*/instance.json")):
        return {"skipped": "other instance registrations require a shared reference inventory"}
    state_file = state_dir / "provider-updates.json"
    if state_dir != instance.area("provider-state") or not state_file.is_file():
        return {"skipped": "installation state unavailable"}
    if json.loads(state_file.read_text()) != state:
        return {"skipped": "installation state changed"}
    directory = directory.resolve()
    references = [json.dumps(state), json.dumps(instance.document)]
    links = list(directory.iterdir()) + list((state_dir / "account-versions").glob("*/*"))
    references.extend(str(link.resolve(strict=True)) for link in links if link.is_symlink())
    site = instance.root / "site.json"
    if site.is_file():
        references.append(site.read_text())
    try:
        paths = candidates(directory, chain(references, _process_paths()))
    except OSError as exc:
        return {"skipped": f"runtime inventory incomplete: {type(exc).__name__}"}
    if apply:
        for path in paths:
            if path.name.startswith("antigravity-cli-"):
                # Validated CLI packages are write-protected against the native updater.
                path.chmod(path.stat().st_mode | 0o200)
            shutil.rmtree(path)
    return {"removed" if apply else "candidates": [p.name for p in paths]}
