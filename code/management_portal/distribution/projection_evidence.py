"""Paths of explicitly declared Workspace evidence in a projection bundle."""
from pathlib import PurePosixPath

from . import layout
from .sanitize import private_path

# Frozen Workspace files a projection reads live in the features area.
EVIDENCE = 'projection_evidence'


def regular_file(root, relative):
    """An exact file under the registered root; every path segment is checked."""
    path = PurePosixPath(relative)
    if not relative or path.is_absolute() or '..' in path.parts or '\\' in relative or path.as_posix() != relative:
        raise ValueError('Projection dependency path must be a canonical relative file')
    if any(private_path(part) for part in path.parts):
        raise ValueError('Projection dependency cannot include private files')
    candidate = layout.physical(root)
    if candidate.is_symlink() or not candidate.is_dir():
        raise ValueError('Projection dependency root is unavailable or linked')
    for part in path.parts:
        candidate = candidate / part
        if candidate.is_symlink():
            raise ValueError('Projection dependency cannot follow links')
    if not candidate.is_file():
        raise ValueError('Projection dependency file is unavailable: ' + relative)
    return candidate
