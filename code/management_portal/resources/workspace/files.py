"""Lineage Workspace file policy.

This module owns the hidden-path rule, file classification and the copy
limits of Handoff preparation. Graph and Program state are intentionally
absent.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import stat

from management_common.secure_paths import open_target


MAX_WORKSPACE_COPY_FILES = 60_000

MAX_WORKSPACE_COPY_BYTES = 2 * 1024 * 1024 * 1024

TEXT_FILE_SUFFIXES = {
    ".c", ".cc", ".conf", ".cpp", ".css", ".csv", ".env.example", ".h", ".hpp",
    ".html", ".ini", ".java", ".js", ".jsx", ".log", ".md", ".markdown", ".mdx",
    ".py", ".rs", ".sh", ".sql", ".tex", ".toml", ".ts", ".tsx", ".txt",
    ".xml", ".yaml", ".yml",
}

IMAGE_SUFFIXES = {".avif", ".bmp", ".gif", ".jpeg", ".jpg", ".png", ".svg", ".webp"}


def hidden_workspace_name(name: str) -> bool:
    return name.startswith(".") or name.casefold() in {
        "secrets", "credentials", "auth", "private_keys", "node_modules", "__pycache__",
    }


def _hidden_workspace_path(rel_path: str) -> bool:
    return any(hidden_workspace_name(part) for part in Path(rel_path).parts)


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


def workspace_file_kind(name: str) -> str:
    """Preview kind of a regular file, from its name."""
    suffix = Path(name).suffix.casefold()
    if suffix in {".md", ".markdown", ".mdx"}:
        return "markdown"
    if suffix == ".json":
        return "json"
    if suffix == ".jsonl":
        return "jsonl"
    if suffix in IMAGE_SUFFIXES:
        return "image"
    if suffix == ".pdf":
        return "pdf"
    if suffix in TEXT_FILE_SUFFIXES:
        return "text"
    return "binary"
