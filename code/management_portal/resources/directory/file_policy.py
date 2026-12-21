"""Visibility and preview rules shared by directory-backed resources."""
from __future__ import annotations

import codecs
import hashlib
from pathlib import Path

TEXT_FILE_SUFFIXES = {
    ".bash", ".bib", ".c", ".cc", ".cfg", ".cjs", ".conf", ".cpp", ".css", ".csv",
    ".diff", ".h", ".hpp", ".htm", ".html", ".ini", ".ipynb", ".java", ".js", ".jsx",
    ".log", ".mjs", ".patch", ".py", ".rs", ".rst", ".scss", ".sh", ".sql", ".tex",
    ".toml", ".ts", ".tsx", ".txt", ".xml", ".yaml", ".yml", ".zsh",
}
TEXT_KINDS = frozenset({"markdown", "json", "jsonl", "text"})
VIDEO_SUFFIXES = {".mp4", ".webm", ".mov", ".mkv"}
IMAGE_SUFFIXES = {".avif", ".bmp", ".gif", ".jpeg", ".jpg", ".png", ".svg", ".webp"}


def hidden_name(name: str) -> bool:
    return name.startswith(".") or name.casefold() in {
        "secrets", "credentials", "auth", "private_keys", "node_modules", "__pycache__",
    }


def hidden_path(parts: tuple[str, ...]) -> bool:
    """Check individual components of an already parsed path."""
    return any(hidden_name(part) for part in parts)


def file_kind(name: str) -> str:
    """Preview kind of a regular file, from its name."""
    suffix = Path(name).suffix.casefold()
    if suffix in {".md", ".markdown", ".mdx"}:
        return "markdown"
    if suffix == ".json":
        return "json"
    if suffix in {".jsonl", ".ndjson"}:
        return "jsonl"
    if suffix in IMAGE_SUFFIXES:
        return "image"
    if suffix in VIDEO_SUFFIXES:
        return "video"
    if suffix == ".pdf":
        return "pdf"
    if suffix in TEXT_FILE_SUFFIXES:
        return "text"
    return "binary"


def file_preview(kind: str, data: bytes, *, truncated: bool) -> dict:
    """Decode a bounded prefix. Only complete, lossless text gets a save version."""
    result = {"binary": True, "truncated": truncated, "text": ""}
    if kind not in TEXT_KINDS:
        return result
    try:
        text = codecs.getincrementaldecoder("utf-8")().decode(data, final=not truncated)
    except UnicodeDecodeError:
        return result
    if "\x00" in text:
        return result
    result.update(binary=False, text=text)
    if not truncated:
        result["version"] = hashlib.sha256(data).hexdigest()
    return result
