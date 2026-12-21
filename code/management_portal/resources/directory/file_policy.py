"""Visibility and preview rules shared by directory-backed resources."""
from __future__ import annotations

from pathlib import Path

TEXT_FILE_SUFFIXES = {
    ".c", ".cc", ".conf", ".cpp", ".css", ".csv", ".env.example", ".h", ".hpp",
    ".html", ".ini", ".java", ".js", ".jsx", ".log", ".md", ".markdown", ".mdx",
    ".py", ".rs", ".sh", ".sql", ".tex", ".toml", ".ts", ".tsx", ".txt",
    ".xml", ".yaml", ".yml",
}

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
    if suffix == ".jsonl":
        return "jsonl"
    if suffix in IMAGE_SUFFIXES:
        return "image"
    if suffix == ".pdf":
        return "pdf"
    if suffix in TEXT_FILE_SUFFIXES:
        return "text"
    return "binary"
