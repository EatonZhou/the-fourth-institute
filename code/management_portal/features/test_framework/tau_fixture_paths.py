"""Run-owned scratch directories for tests that must start outside a Git checkout."""
from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path

from management_portal.runtime.shared_state import atomic_replace_json
from management_common.file.permissions import assert_private_directory
from management_common.owned_path_deletion import remove_path


def fixture_root(root: Path) -> Path:
    """Registrable content belongs to an area; evidence stays in runtime."""
    return content_root_for_scope(hashlib.sha256(str(root.resolve()).encode()).hexdigest())


def content_root_for_scope(scope_id: str) -> Path:
    from management_common.instance.locations import current_instance
    return current_instance().area('features') / 'test-framework/fixtures' / ('tfi-tau-fixture-' + scope_id)


def inspect_content(root: Path) -> Path | None:
    receipt = root / 'content-fixture.json'
    if receipt.is_symlink():
        raise ValueError('TAU content fixture receipt cannot be a symlink')
    if not receipt.exists():
        return None
    record = json.loads(receipt.read_text())
    path = fixture_root(root)
    if record.get('evidence_dir') != str(root.resolve()):
        raise ValueError('TAU content fixture belongs to another case')
    if path.is_symlink() or path.resolve() != path:
        raise ValueError('TAU content fixture cannot escape its area')
    if path.exists():
        assert_private_directory(path)
        stat = path.stat()
        if not path.is_dir() or [stat.st_dev, stat.st_ino] != record.get('identity'):
            raise ValueError('TAU content fixture directory was replaced')
    return path


def prepare_content(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    existing = inspect_content(root)
    if existing is not None:
        if not existing.is_dir():
            raise ValueError('TAU content fixture was already removed')
        return existing
    path = fixture_root(root)
    if path.resolve() != path:
        raise ValueError('TAU content fixture cannot escape its area')
    path.mkdir(parents=True, mode=0o700)
    assert_private_directory(path)
    stat = path.stat()
    atomic_replace_json(root / 'content-fixture.json', {
        'evidence_dir': str(root.resolve()), 'identity': [stat.st_dev, stat.st_ino],
    })
    return path


def _bases() -> list[Path]:
    from management_common.instance.locations import current_instance
    # Service TMPDIR may be the instance's runtime/tmp, which is deliberately
    # not registrable content. Keep legacy bases for validating old receipts.
    return list(dict.fromkeys(Path(p).resolve() for p in (
        current_instance().area('features'), tempfile.gettempdir(), '/var/tmp', '/tmp')))


def _name(root: Path) -> str:
    return 'tfi-tau-fixture-' + hashlib.sha256(str(root.resolve()).encode()).hexdigest()


def _inside_checkout(path: Path) -> bool:
    return any((parent / '.git').exists() or (parent / '.git').is_symlink()
               for parent in (path, *path.parents))


def _receipt(root: Path) -> Path:
    path = root / 'standalone-fixture.json'
    if path.is_symlink():
        raise ValueError('TAU fixture receipt cannot be a symlink')
    return path


def inspect(root: Path) -> tuple[Path, dict] | None:
    """Validate ownership before cleanup; never accept an arbitrary manifest path."""
    root = root.resolve()
    receipt = _receipt(root)
    if not receipt.exists():
        return None
    record = json.loads(receipt.read_text())
    path = Path(record['path'])
    if path.name != _name(root) or path.parent not in _bases() or path.is_symlink():
        raise ValueError('TAU standalone fixture path is not owned by this case')
    if record.get('evidence_dir') != str(root):
        raise ValueError('TAU standalone fixture belongs to another case')
    if path.exists():
        assert_private_directory(path)
        stat = path.stat()
        if not path.is_dir() or [stat.st_dev, stat.st_ino] != record.get('identity'):
            raise ValueError('TAU standalone fixture directory was replaced')
    return path, record


def prepare(root: Path) -> Path:
    from management_common.instance.locations import current_instance
    root = root.resolve()
    existing = inspect(root)
    if existing is not None:
        path, _ = existing
        if not path.is_dir():
            raise ValueError('TAU standalone fixture was already removed')
        return path
    root.mkdir(parents=True, exist_ok=True)
    for base in _bases():
        if not base.is_dir() or _inside_checkout(base):
            continue
        path = base / _name(root)
        try:
            current_instance().reference(path)
        except ValueError:
            continue
        # A directory without this case's ownership receipt is never deleted.
        path.mkdir(mode=0o700)
        assert_private_directory(path)
        stat = path.stat()
        atomic_replace_json(_receipt(root), {
            'path': str(path), 'evidence_dir': str(root),
            'identity': [stat.st_dev, stat.st_ino],
        })
        return path
    raise ValueError('No standalone TAU fixture location outside Git checkouts is available')


def cleanup(root: Path) -> list[str]:
    existing = inspect(root)
    if existing is None:
        return []
    path, _ = existing
    if path.exists():
        remove_path(path)
    return [str(path)]
