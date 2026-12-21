"""Project rename enlists ID references and declared directory owners atomically.

The common move journal prepares files, commits registrations and old-directory
cleanup, then reconciles Provider cwd and Git worktrees. Cross-filesystem copies
first terminate affected executions. User-authored text is not a path registry.
"""
from __future__ import annotations
from management_common.database.identifiers import quote_identifier

from management_common.portal.paths import path as portal_path

import copy
import hashlib
import fnmatch
import json
import logging
import os
import re
import subprocess
import time
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from management_common.portal.database import portal_database
from management_common.feature_contributions import contributions
from management_portal import permission_system; from management_portal.resources import project_registry

LOGGER = logging.getLogger(__name__)

PROJECTS_ROOT = portal_path("projects")
HOME = Path.home()
# Places outside Portal whose configuration may run code in a Project.
SYSTEMD_UNIT_DIRS = (HOME / ".config/systemd/user", Path("/etc/systemd/system"))
SERVICE_SCRIPT_ROOTS = (Path(__file__).resolve().parents[2] / "scripts",)
MOUNTINFO = Path("/proc/self/mountinfo")
SCAN_TIMEOUT_SECONDS = 1800

class RenameBlocked(Exception):
    """The rename cannot run now; ``details`` names what blocks it."""

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.details = details


@dataclass(frozen=True)
class ProjectRename:
    old_id: str
    new_id: str
    old_root: Path
    new_root: Path
    projects_root: Path = PROJECTS_ROOT

    @property
    def renames_id(self) -> bool:
        return self.old_id != self.new_id

    @property
    def moves(self) -> bool:
        return self.old_root != self.new_root

    def path_pairs(self) -> list[tuple[str, str]]:
        """Old and new spellings of the directory, the longest first."""
        if not self.moves:
            return []
        pairs = list(dict.fromkeys([(str(self.old_root), str(self.new_root)),
                                   (self.old_root.as_posix(), self.new_root.as_posix())]))
        try:
            old_relative = self.old_root.relative_to(self.projects_root).as_posix()
            new_relative = self.new_root.relative_to(self.projects_root).as_posix()
        except ValueError:
            return pairs
        # Current registrations use area references, including absent paths.
        # Rewrite them alongside physical paths; IDs and bindings stay stable.
        pairs.append(("projects:" + old_relative, "projects:" + new_relative))
        # Older records may still use this spelling during conversion.
        pairs.append(("/Projects/" + old_relative, "/Projects/" + new_relative))
        return pairs


class Rewriter:
    """Rewrites one value: the old ID where it is a whole value, the old directory in paths."""

    def __init__(self, change: ProjectRename) -> None:
        self.change = change
        pairs = change.path_pairs()
        self._replacement = dict(pairs)
        # A path starts after a separator and ends where a path name could not continue;
        # "/x/projects/A" and "/projects/AB" are other paths.
        self._paths = re.compile(
            r"(?<![\w.~-])(?:" + "|".join(
                (r"(?<!:)" if old.startswith("projects:") else "") + re.escape(old)
                for old, _new in pairs) + r")(?![\w@+-]|\.\w)"
        ) if pairs else None
        self._segment = re.compile(
            r"(^|:)project:" + re.escape(change.old_id) + r"(?=$|:)"
        ) if change.renames_id else None
    def path(self, text: str) -> str:
        if self._paths is None:
            return text
        return self._paths.sub(lambda match: self._replacement[match.group(0)], text)

    def value(self, text: str) -> str:
        """A whole string value or JSON key."""
        if self.change.renames_id and text == self.change.old_id:
            return self.change.new_id
        text = self.path(text)
        if self._segment is not None:
            text = self._segment.sub(lambda match: match.group(1) + "project:" + self.change.new_id, text)
        return text

# -- planning -----------------------------------------------------------------


def plan(project_id: str, new_project_id: str, *, projects_root: Path | None = None) -> ProjectRename:
    """Check that ``project_id`` can become ``new_project_id`` and where it moves."""
    root = Path(projects_root or PROJECTS_ROOT).resolve(strict=False)
    new_id = project_registry.clean_new_project_id(new_project_id)
    document = project_registry.load()
    projects = [item for item in document.get("projects") or [] if isinstance(item, dict)]
    record = next((item for item in projects if str(item.get("id") or "").strip() == str(project_id or "").strip()), None)
    if record is None:
        raise KeyError(f"Project 不存在：{project_id}")
    old_id = str(record["id"]).strip()
    if any(str(item.get("id") or "").strip() == new_id for item in projects if item is not record):
        raise RenameBlocked(f"Project ID 已存在：{new_id}", new_project_id=new_id)
    if old_id != new_id:
        project_registry.require_name_available(new_id)
    if old_id != new_id and (
        old_id in document["status_vocab"]
        or any(old_id in (tag.get("id"), tag.get("folder")) for tag in document["tag_vocab"] if isinstance(tag, dict))
    ):
        raise RenameBlocked(f"Project ID {old_id} 同时是 Project 状态或知识标签，不能按 ID 改名", project_id=old_id)
    old_root = project_registry.runtime_path(record.get("path"))
    if old_root is None:
        raise RenameBlocked(f"Project 登记缺少路径：{old_id}")
    if root not in old_root.parents:
        raise RenameBlocked(f"Project 目录不在 {root} 中：{old_root}", path=str(old_root))
    new_root = (root / new_id).resolve(strict=False)
    change = ProjectRename(old_id, new_id, old_root, new_root, projects_root=root)
    if not change.renames_id and not change.moves:
        raise ValueError("新的 Project ID 与目录都和现在相同")
    if not old_root.is_dir():
        raise RenameBlocked(f"Project 目录不存在：{old_root}", path=str(old_root))
    if change.moves and (new_root.exists() or new_root.is_symlink()):
        raise RenameBlocked(f"目标目录已存在：{new_root}", path=str(new_root))
    if change.moves and new_root.is_relative_to(old_root):
        raise ValueError("Project 目录不能移到自己里面")
    return change


# -- database -------------------------------------------------------------------


@dataclass
class DatabaseChanges:
    tables: dict[str, int] = field(default_factory=dict)
    registry: dict[str, set[str]] = field(default_factory=dict)

    def report(self) -> dict[str, Any]:
        return {"tables": dict(sorted(self.tables.items())), "rows": sum(self.tables.values())}


def _project_reference(document, old_id, new_id):
    result = copy.deepcopy(document)
    for record in result.get("projects", []):
        if record.get("id") == old_id:
            record["id"] = new_id
            if (record.get("directory") or {}).get("owner_id") == old_id:
                record["directory"]["owner_id"] = new_id
    return result


def _rename_registry(connection, change, changes, *, apply):
    from contextlib import nullcontext
    from management_portal.resources.registry_store import get_registry_store, collection_tables, feature_registry_owners
    registry = get_registry_store()
    tables = collection_tables()
    rewrites = {project_registry.COLLECTION: _project_reference}
    for _, owner in feature_registry_owners():
        for kind, rewrite in owner.get("rename_project", {}).items():
            if kind not in owner["tables"]:
                raise ValueError(f"Unowned registry collection: {kind}")
            rewrites[kind] = rewrite
    collections = tuple(rewrites)
    # Use the same collection locks and revision allocator as ordinary writers;
    # re-read after acquiring them, so concurrent unrelated edits are retained.
    with (registry.writer(*collections, connection=connection) if apply else nullcontext(None)) as writer:
        for collection in collections:
            if writer is None:
                rows = connection.execute(
                    f"SELECT document_id,document_json FROM {quote_identifier(registry.database.schema)}.{quote_identifier(tables[collection])} WHERE collection=%s",
                    (collection,)).fetchall()
                documents = {row["document_id"]: json.loads(row["document_json"]) if isinstance(row["document_json"], str) else row["document_json"] for row in rows}
            else:
                documents = writer.documents(collection)
            if collection == project_registry.COLLECTION:
                projects = documents.get(project_registry.DOCUMENT_ID, {}).get("projects", [])
                if any(row.get("id") == change.new_id for row in projects):
                    raise RenameBlocked("Project ID 已存在：" + change.new_id)
            for document_id, before in documents.items():
                if collection == project_registry.COLLECTION and document_id != project_registry.DOCUMENT_ID:
                    continue
                after = rewrites[collection](before, change.old_id, change.new_id)
                if after == before:
                    continue
                changes.registry.setdefault(collection, set()).add(document_id)
                name = "resource_registry." + tables[collection]
                changes.tables[name] = changes.tables.get(name, 0) + 1
                if writer:
                    writer.put(collection, document_id, after)


def rewrite_database(connection, change: ProjectRename, *, apply: bool) -> DatabaseChanges:
    """Join the Society snapshot or transaction, in the same lock order for every rename."""
    from .repo_store import rename_project
    from .workspace.store import rename_project as rename_workspaces

    changes = DatabaseChanges()
    if change.renames_id:
        _rename_registry(connection, change, changes, apply=apply)
        repos = rename_project(connection, change.old_id, change.new_id, apply=apply)
        if repos:
            changes.registry['repo'] = set(repos)
            changes.tables['resource_registry.repo_records'] = len(repos)
        # Registry and Repo first, then Workspace, installed features in declared
        # order (WALL before Workbench), permissions and finally nested paths.
        for rename in (rename_workspaces, *(owner for _, owner in contributions("project.rename_transaction"))):
            changes.tables.update(rename(connection, change.old_id, change.new_id, apply=apply))
        moved = permission_system.rename_element(connection, change.old_id, change.new_id, apply=apply)
        if moved:
            changes.tables["permission.scheme_nodes.path"] = moved
    if change.moves and apply:
        from management_portal.resources.directory_move_owner import relocate_nested
        relocate_nested(connection, change.old_root, change.new_root)
    if change.moves and change.renames_id and apply:
        from management_common.instance.locations import stored_location
        from management_portal.resources.registry_store import get_registry_store
        with get_registry_store().writer(project_registry.COLLECTION, connection=connection) as writer:
            document = writer.get(project_registry.COLLECTION, project_registry.DOCUMENT_ID)
            for record in document['projects']:
                if record['id'] == change.new_id:
                    record['path'] = stored_location(change.new_root)
            writer.put(project_registry.COLLECTION, project_registry.DOCUMENT_ID, document)
    return changes


# -- outside Portal -----------------------------------------------------------


def _mount_points() -> list[Path]:
    points: list[Path] = []
    try:
        lines = MOUNTINFO.read_text(encoding="utf-8").splitlines()
    except OSError:
        return points
    for line in lines:
        fields = line.split(" ")
        if len(fields) > 4:
            points.append(Path(re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), fields[4])))
    return points


def external_blockers(change: ProjectRename, rewriter: Rewriter) -> list[dict[str, str]]:
    """Mounts and services that use the directory; Portal cannot move them along."""
    if not change.moves:
        return []
    blockers: list[dict[str, str]] = []
    for point in _mount_points():
        if point == change.old_root or change.old_root in point.parents:
            blockers.append({"kind": "mount", "path": str(point)})
    # Native mount detection supplements Linux mountinfo on macOS and Windows.
    # Never descend into another mounted filesystem during a Project move.
    seen_mounts = {item["path"] for item in blockers}
    deadline = time.monotonic() + SCAN_TIMEOUT_SECONDS
    for directory, folders, _files in os.walk(change.old_root, followlinks=False):
        if time.monotonic() >= deadline:
            raise TimeoutError("Project mount scan timed out")
        if os.path.ismount(directory):
            if directory not in seen_mounts:
                blockers.append({"kind": "mount", "path": directory})
            folders[:] = []
    for directory in SYSTEMD_UNIT_DIRS:
        for unit in sorted(directory.glob("*")) if directory.is_dir() else ():
            if not unit.is_file() or unit.suffix not in (".service", ".timer", ".path", ".socket", ".mount"):
                continue
            try:
                text = unit.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if rewriter.path(text) != text:
                blockers.append({"kind": "systemd_unit", "path": str(unit)})
    return blockers


def external_references(change: ProjectRename) -> list[str]:
    """Service scripts that name the old directory; reported, never changed."""
    if not change.moves:
        return []
    roots = [str(root) for root in SERVICE_SCRIPT_ROOTS if root.is_dir()]
    if not roots:
        return []
    return _grep_files([str(change.old_root)], roots, extra=("--exclude-dir=state", "--exclude=*.log"))


def _grep_files(patterns: Iterable[str], roots: list[str], *, extra: tuple[str, ...] = ()) -> list[str]:
    """Text files under ``roots`` that contain any of the fixed ``patterns``."""
    needles = tuple(pattern.encode("utf-8") for pattern in patterns)
    overlap = max((len(needle) for needle in needles), default=1) - 1
    excluded_dirs = [item.partition("=")[2] for item in extra if item.startswith("--exclude-dir=")]
    excluded_files = [item.partition("=")[2] for item in extra if item.startswith("--exclude=")]
    if any(not item.startswith(("--exclude-dir=", "--exclude=")) for item in extra):
        raise ValueError("Unsupported file scan filter")
    result: set[str] = set()
    deadline = time.monotonic() + SCAN_TIMEOUT_SECONDS
    for root in roots:
        for directory, folders, files in os.walk(root, followlinks=False):
            if time.monotonic() >= deadline:
                raise TimeoutError("Project reference scan timed out")
            folders[:] = [name for name in folders if not any(fnmatch.fnmatchcase(name, pattern) for pattern in excluded_dirs)]
            for name in files:
                if any(fnmatch.fnmatchcase(name, pattern) for pattern in excluded_files):
                    continue
                path = Path(directory) / name
                if path.is_symlink() or not path.is_file():
                    continue
                try:
                    matched, binary, tail = False, False, b""
                    with path.open("rb") as stream:
                        while chunk := stream.read(128 * 1024):
                            if time.monotonic() >= deadline:
                                raise TimeoutError("Project reference scan timed out")
                            if b"\0" in chunk:
                                binary = True
                                break
                            data = tail + chunk
                            matched = matched or any(needle in data for needle in needles)
                            tail = data[-overlap:] if overlap else b""
                except TimeoutError:
                    raise
                except OSError as exc:
                    LOGGER.warning("Cannot scan Project reference %s: %s", path, exc)
                    continue
                if matched and not binary:
                    result.add(str(path))
    return sorted(result)


# -- files ----------------------------------------------------------------------


@dataclass
class FileChanges:
    rewritten: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    provider_state: list[str] = field(default_factory=list)
    errors: list[dict[str, str]] = field(default_factory=list)

    def report(self) -> dict[str, Any]:
        return {
            "rewritten_count": len(self.rewritten),
            "rewritten": self.rewritten[:200],
            "links": self.links,
            "provider_state": self.provider_state,
            **({"errors": self.errors} if self.errors else {}),
        }

    def fail(self, path: object, exc: BaseException) -> None:
        self.errors.append({"path": str(path), "error": str(exc) or type(exc).__name__})


# -- the rename -------------------------------------------------------------------


@contextmanager
def _rename_lock() -> Iterator[None]:
    """One rename at a time across Portal instances."""
    database = portal_database(schema="society")
    digest = hashlib.sha256(f"{database.schema}:project-rename".encode()).digest()
    with database.advisory_lock(int.from_bytes(digest[:8], "big", signed=True)):
        yield


def _announce(changes: DatabaseChanges) -> None:
    from management_portal.resources.registry_store import announce_registry_changes

    project_registry.clear_cache()
    for collection, document_ids in sorted(changes.registry.items()):
        announce_registry_changes(collection, {document_id: "updated" for document_id in document_ids})


def rename_project(
    project_id: str,
    new_project_id: str,
    actor: str,
    *,
    dry_run: bool = False,
    execution_control,
) -> dict[str, Any]:
    # Papers and the other objects of a feature's shared library live outside
    # the project folder; their relations to the project follow the new ID.

    def relate(write: bool) -> dict[str, list[str]]:
        return {feature: relate_project(change.old_id, change.new_id, write=write)
                for feature, relate_project in contributions("project.relations")}

    control = execution_control
    from .project_deletion_effects import exclusive

    with _rename_lock(), ExitStack() as names:
        if not dry_run:
            # A WALL registration, deletion or creation can use either name.
            # Hold both from validation through the committed rename.
            for name in sorted({str(project_id).strip(), project_registry.clean_new_project_id(new_project_id)}):
                names.enter_context(exclusive(name))
        change = plan(project_id, new_project_id)
        rewriter = Rewriter(change)
        resident_ids = control.affected_residents(change)
        blockers = external_blockers(change, rewriter)
        report: dict[str, Any] = {
            "project_id": change.new_id,
            "previous_project_id": change.old_id,
            "path": str(change.new_root),
            "previous_path": str(change.old_root),
            "dry_run": bool(dry_run),
            "resident_ids": resident_ids,
            "external_references": external_references(change),
        }
        if dry_run:
            if change.moves:
                from management_common.directory.cleanup_store import DirectoryCleanupStore

                queue = DirectoryCleanupStore()
                with queue.database.snapshot() as connection:
                    for path in (change.old_root, change.new_root):
                        try:
                            queue.check_available(path, connection=connection)
                        except FileExistsError as exc:
                            blockers.append({"kind": "directory_reservation", "path": str(path), "reason": str(exc)})
            database = control.rewrite_database(change, apply=False)
            return {
                **report,
                "database": database.report(),
                "files": FileChanges().report(),
                "relations": relate(write=False),
                "busy_resident_ids": control.busy(resident_ids),
                "blockers": blockers,
            }
        if blockers:
            raise RenameBlocked("Project 目录被 Portal 之外的挂载或服务使用，先迁移它们再改名", blockers=blockers)
        with control.move_scope(resident_ids) as terminate:
            from management_common.directory.move_store import DirectoryMoveStore
            record = project_registry.project(project_id)
            directory = (record or {}).get('directory')
            if record is None or record.get('id') != change.old_id or directory != {'owner_id': change.old_id}:
                raise RuntimeError('Project directory metadata must identify the Project being renamed')
            if change.moves:
                _operation, database = DirectoryMoveStore().move(change.old_root, change.new_root,
                    owner_id=change.new_id, actor=actor,
                    terminate=terminate,
                    database=portal_database(schema='society'),
                    update=lambda connection, source, target: control.rewrite_database(
                        change, apply=True, connection=connection),
                    dependencies=control.reconcile_dependencies)
            else:
                database = control.rewrite_database(change, apply=True)
            files = FileChanges()
            relations = relate(write=True)
            from management_portal.identity.avatar_store import scope_avatar_store, scope_subject

            scope_avatar_store().move(scope_subject("project", change.old_id), scope_subject("project", change.new_id))
        _announce(database)
        return {**report, "database": database.report(), "files": files.report(), "relations": relations}
