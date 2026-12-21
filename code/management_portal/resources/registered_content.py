"""Filesystem facts in an indexed resource record, without delivery policy."""
from dataclasses import dataclass
from pathlib import Path

from management_common.instance.locations import located_path


@dataclass(frozen=True)
class RegisteredContent:
    kind: str
    path: Path
    stored: str
    projects: frozenset[str]
    is_directory: bool


# The indexed source can name a primary file or another checkout. A declared
# canonical location remains authoritative even when it has disappeared.
_ROOTS = {
    "repo": ("canonical_checkout", "repository", "canonical checkout"),
    "article": ("canonical_root", "article", "canonical root"),
    "skill": ("content_root", "Skill", "registered content root"),
    "paper": (None, "paper", "registered package"),
}


def registered_location(record):
    """An identity can still be registered before any content is attached."""
    root = _ROOTS.get(record.get("resource_type"))
    field = root[0] if root else None
    canonical = record.get("attributes", {}).get(field) if field else None
    return canonical or record.get("source", {}).get("path")


def registered_content(record) -> RegisteredContent | None:
    kind = record.get("resource_type")
    attributes = record.get("attributes", {})
    _, label, description = _ROOTS.get(kind, (None, kind, "registered content"))
    stored = registered_location(record)
    if not stored and kind not in _ROOTS:
        return None
    error = f"Selected {label} has no available {description}"
    if not stored:
        raise ValueError(error)
    path = Path(located_path(stored))
    if path.is_symlink():
        raise ValueError(f"{error}: symlink")
    directory = path.is_dir()
    if not path.is_absolute() or not (directory or path.is_file()):
        raise ValueError(error)
    if kind in {"repo", "article", "paper"} and not directory:
        raise ValueError(error)
    projects = attributes.get("project_ids") or []
    if not isinstance(projects, (list, tuple)) or any(not isinstance(p, str) or not p for p in projects):
        raise ValueError(f"Invalid {label} project associations")
    return RegisteredContent(kind, path, str(stored), frozenset(projects), directory)


def registered_content_path(record) -> Path | None:
    content = registered_content(record)
    return content.path if content else None
