"""Workspace Handoff copy limits and authorized linked-file access."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import stat

from management_common.secure_paths import open_target


MAX_WORKSPACE_COPY_FILES = 60_000

MAX_WORKSPACE_COPY_BYTES = 2 * 1024 * 1024 * 1024


@contextmanager
def open_linked_file(path: Path):
    """Open the already authorized real path without following a replacement link."""
    with ExitStack() as stack:
        try:
            fd, info = stack.enter_context(open_target(path.parent, (path.name,)))
        except ValueError as exc:
            raise PermissionError("preview target changed during authorization") from exc
        if not stat.S_ISREG(info.st_mode):
            raise PermissionError("linked document must be a regular file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            yield stream
