"""Relocate the path references generated for a Workspace's managed Python envs."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shlex
import stat
import tempfile


_BIN_FOLDERS = ('bin', 'Scripts')
_PYTHON_NAME = re.compile(r'python(?:w|[0-9.]+t?)?(?:\.exe)?$', re.IGNORECASE)
_CONFIG_PATH_FIELDS = {'home', 'executable', 'base-executable', 'base-prefix', 'base-exec-prefix'}
_ACTIVATION_SCRIPTS = {'activate', 'activate.bat', 'activate.csh', 'activate.fish', 'activate.nu', 'activate.ps1'}


def _real_directory(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISDIR(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400


def _read_file(path):
    if path.is_symlink() or not path.is_file():
        return None
    return path.read_bytes()


def _replace_file(path, content):
    mode = stat.S_IMODE(path.lstat().st_mode)
    with tempfile.TemporaryDirectory(prefix='.portal-venv-', dir=path.parent) as staging:
        candidate = Path(staging) / path.name
        candidate.write_bytes(content)
        candidate.chmod(mode)
        candidate.replace(path)


def _mapped(path, source, target):
    return target / path.relative_to(source) if path.is_absolute() and path.is_relative_to(source) else path


def _python_root(path, venv, boundary):
    if not path.is_absolute():
        return None
    for parent in venv.parents:
        if not parent.is_relative_to(boundary):
            break
        candidate = parent / '.python'
        if path.is_relative_to(candidate) and _real_directory(candidate):
            return candidate
    return None


def _rewrite_entry(data, before, after):
    old, new = os.fsencode(before), os.fsencode(after)
    first, newline, rest = data.partition(b'\n')
    line = first.removesuffix(b'\r')
    lead = b'#!' + old
    if line.startswith(lead) and line[len(lead):len(lead) + 1] in (b'', b' ', b'\t'):
        args = line[len(lead):]
        if b' ' not in new and b'\t' not in new and len(new) + len(args) < 120:
            return b'#!' + new + args + (b'\r' if first.endswith(b'\r') else b'') + newline + rest
        # distlib/uv's shell prologue can launch paths with spaces or longer
        # than the kernel's shebang limit while remaining valid Python.
        quoted = os.fsencode(shlex.quote(str(after)))
        return b'#!/bin/sh\n\'\'\'exec\' ' + quoted + args + b' "$0" "$@"\n\' \'\'\'\n' + rest
    if line == b'#!/bin/sh':
        second, sep, tail = rest.partition(b'\n')
        if second.startswith(b"'''exec' "):
            for quoted in (b'"' + old + b'"', os.fsencode(shlex.quote(str(before))), old):
                prefix = b"'''exec' " + quoted
                if second.startswith(prefix) and second[len(prefix):len(prefix) + 1] in (b' ', b'\t'):
                    return first + newline + b"'''exec' " + os.fsencode(shlex.quote(str(after))) + second[len(prefix):] + sep + tail
    return data


def reconcile_environment(venv, *, source, target):
    """Fix one environment inside target. Only Workspace-local Python is managed."""
    venv = Path(venv)
    source, target = Path(source), Path(target)
    if not venv.is_relative_to(target) or venv.resolve() != venv:
        return 0
    config = venv / 'pyvenv.cfg'
    data = _read_file(config)
    if data is None:
        return 0
    lines = data.splitlines(keepends=True)
    home = next((line.partition(b'=')[2].strip() for line in lines if line.partition(b'=')[0].strip() == b'home'), b'')
    if not home:
        return 0
    managed = _python_root(_mapped(Path(os.fsdecode(home)), source, target), venv, target)
    if managed is None:
        return 0

    changes = 0
    config_lines = []
    for line in lines:
        key, sep, value = line.partition(b'=')
        if sep and os.fsdecode(key.strip()) in _CONFIG_PATH_FIELDS:
            old = Path(os.fsdecode(value.strip()))
            new = _mapped(old, source, target)
            if new != old:
                start = len(value) - len(value.lstrip())
                end = len(value.rstrip())
                line = key + sep + value[:start] + os.fsencode(new) + value[end:]
        config_lines.append(line)
    new_config = b''.join(config_lines)
    if new_config != data:
        _replace_file(config, new_config)
        changes += 1

    for name in _BIN_FOLDERS:
        bin_dir = venv / name
        if not _real_directory(bin_dir):
            continue
        before_dir = source / bin_dir.relative_to(target)
        links = sorted(bin_dir.iterdir())
        interpreter_names = [item.name for item in links if _PYTHON_NAME.fullmatch(item.name)]
        for path in links:
            if path.is_symlink():
                original = Path(os.readlink(path))
                mapped = _mapped(original, source, target)
                if original.is_absolute() and _PYTHON_NAME.fullmatch(path.name) and mapped.resolve().is_relative_to(managed):
                    with tempfile.TemporaryDirectory(prefix='.portal-venv-', dir=bin_dir) as staging:
                        candidate = Path(staging) / path.name
                        candidate.symlink_to(os.path.relpath(mapped, start=bin_dir))
                        candidate.replace(path)
                    changes += 1
                continue
            if before_dir == bin_dir or not path.is_file() or path.stat().st_size > 1024**2:
                continue
            if path.name in _ACTIVATION_SCRIPTS:
                content = _read_file(path)
                old = os.fsencode(before_dir.parent)
                new = os.fsencode(venv)
                updated = content.replace(old, new)
            else:
                with path.open('rb') as stream:
                    if stream.read(2) != b'#!':
                        continue
                    content = b'#!' + stream.read()
                updated = content
                for interpreter in interpreter_names:
                    updated = _rewrite_entry(updated, before_dir / interpreter, bin_dir / interpreter)
            if updated != content:
                _replace_file(path, updated)
                changes += 1
    return changes


def reconcile_moved_workspaces(source, target):
    """Run after the files move, before the move owner reports completion."""
    source, target = Path(source), Path(target)
    if not source.is_absolute() or not target.is_absolute() or target.resolve() != target:
        raise ValueError('Workspace environment relocation needs real absolute move roots')
    if not _real_directory(target):
        return 0
    changed = 0

    def failed(error):
        raise error

    for directory, folders, files in os.walk(target, onerror=failed, followlinks=False):
        here = Path(directory)
        folders[:] = [name for name in folders if name not in {'.git', '.python', 'HDD'} and _real_directory(here / name)]
        if 'pyvenv.cfg' in files:
            changed += reconcile_environment(here, source=source, target=target)
            folders[:] = []
    return changed
