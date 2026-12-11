from __future__ import annotations

import copy
import json
import os
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


DEFAULT_RESOURCE_TYPES_PATH = Path(__file__).resolve().parents[2] / "config" / "resource-types"


def resource_declaration_paths(directory: Path) -> list[Path]:
    """Return declarations shipped with this registry, including installed feature packages."""
    paths = [path for path in directory.glob("*.json") if path.name != "_registry.json"]
    if directory.parts[-2:] == ("config", "resource-types"):
        features = directory.parent.parent / "management_portal" / "features"
        paths.extend(features.glob("*/resource_types/*.json"))
    return sorted(paths, key=lambda path: (path.name, path))


@dataclass(frozen=True)
class ParsedResourceId:
    resource_id: str
    resource_type: str
    code: str


@dataclass(frozen=True)
class _Declarations:
    signature: tuple
    metadata: dict
    declarations: dict
    types: dict
    exceptions: dict
    id_pattern: re.Pattern


class ResourceTypeRegistry:
    """Canonical resource type and ID rules loaded from repository declarations."""

    # Parsing many IDs in one request must not repeatedly stat the directory.
    RECHECK_SECONDS = 1.0

    def __init__(self, directory: str | Path | None = None) -> None:
        self.path = Path(directory or DEFAULT_RESOURCE_TYPES_PATH).expanduser()
        self._snapshot: _Declarations | None = None
        self._refresh = {}
        self._checked_at = 0.0

    def _signature(self) -> tuple:
        try:
            paths = [self.path / "_registry.json", *resource_declaration_paths(self.path)]
            files = []
            for path in paths:
                stat = path.stat()
                files.append((path, stat.st_mtime_ns, stat.st_size))
        except OSError as exc:
            raise RuntimeError("TFI Portal resource type registry is unavailable") from exc
        return tuple(files)

    def _load(self) -> _Declarations:
        snapshot = self._snapshot
        if snapshot is not None and time.monotonic() - self._checked_at < self.RECHECK_SECONDS:
            return snapshot
        ticket = object()
        pid = os.getpid()
        publisher = self._refresh.setdefault(pid, ticket) is ticket
        if not publisher and snapshot is not None:
            return snapshot
        # A second cold reader can build its own view; only one reader publishes.
        try:
            signature = self._signature()
            if snapshot is None or signature != snapshot.signature:
                snapshot = self._read_declarations(signature)
            if publisher:
                self._snapshot = snapshot
                self._checked_at = time.monotonic()
            return snapshot
        finally:
            if publisher:
                self._refresh.pop(pid)

    def _read_declarations(self, signature: tuple) -> _Declarations:
        try:
            payload = json.loads((self.path / "_registry.json").read_text(encoding="utf-8"))
            declarations = {}
            for path, _, _ in signature[1:]:
                if path.stem in declarations:
                    raise RuntimeError(f"duplicate resource type declaration: {path.stem}")
                definition = json.loads(path.read_text(encoding="utf-8"))
                self._validate_declaration(path.stem, definition)
                declarations[path.stem] = definition
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("TFI Portal resource type registry is unavailable") from exc
        exceptions = payload.get("id_exceptions") if isinstance(payload, dict) else None
        types = {key: value for key, value in declarations.items() if key not in (exceptions or {})}
        if not isinstance(types, dict) or not types:
            raise RuntimeError("TFI Portal resource type registry has no types")
        if not isinstance(exceptions, dict):
            raise RuntimeError("TFI Portal resource type registry has invalid ID exceptions")
        type_pattern = str(payload.get("type_pattern") or "")
        code_pattern = str(payload.get("code_pattern") or "")
        try:
            id_pattern = re.compile(
                rf"^(?P<type>{type_pattern})_(?P<code>{code_pattern})$"
            )
        except re.error as exc:
            raise RuntimeError("TFI Portal resource type registry has invalid patterns") from exc
        declared_exceptions = {key: value for key, value in exceptions.items() if isinstance(value, dict)}
        return _Declarations(signature, payload, declarations, types, declared_exceptions, id_pattern)

    @staticmethod
    def _validate_declaration(name: str, definition: object) -> None:
        required = {"type", "category", "title", "description", "provider", "catalog_section",
                    "catalog_order", "registerable", "scope", "unit", "enabled_by_default"}
        if not isinstance(definition, dict) or not required <= definition.keys() or definition["type"] != name:
            raise RuntimeError(f"invalid resource type declaration: {name}")
        title = definition["title"]
        if not isinstance(title, dict) or not all(isinstance(title.get(lang), str) and title[lang] for lang in ("zh", "en")):
            raise RuntimeError(f"invalid resource type title: {name}")
        if definition["scope"] not in {"shared", "project", "lineage"} or not definition["unit"]:
            raise RuntimeError(f"invalid resource type scope/unit: {name}")
        if any(type(definition[field]) is not bool for field in ("registerable", "enabled_by_default")):
            raise RuntimeError(f"invalid resource type flags: {name}")
        if type(definition["catalog_order"]) is not int:
            raise RuntimeError(f"invalid resource type catalog order: {name}")
        provider = definition["provider"]
        pattern = (r"management_portal\.(?:resources\.providers|features\.[a-z][a-z_0-9]*)"
                   r"(?:\.[a-z_][a-z_0-9]*)+:[A-Za-z_][A-Za-z_0-9]*")
        if not isinstance(provider, str) or (provider and not re.fullmatch(pattern, provider)):
            raise RuntimeError(f"invalid resource type provider: {name}")

    @property
    def declarations(self) -> dict[str, dict[str, object]]:
        snapshot = self._load()
        return copy.deepcopy(snapshot.declarations)

    @property
    def metadata(self) -> dict[str, object]:
        snapshot = self._load()
        return copy.deepcopy(snapshot.metadata)

    def declaration(self, resource_type: str) -> dict[str, object]:
        snapshot = self._load()
        if resource_type not in snapshot.declarations:
            raise ValueError(f"unregistered resource type: {resource_type}")
        return copy.deepcopy(snapshot.declarations[resource_type])

    @property
    def types(self) -> frozenset[str]:
        snapshot = self._load()
        return frozenset(snapshot.types)

    @property
    def id_exception_types(self) -> frozenset[str]:
        snapshot = self._load()
        return frozenset(snapshot.exceptions)

    def is_registered(self, resource_type: str) -> bool:
        clean_type = str(resource_type or "").strip()
        snapshot = self._load()
        return clean_type in snapshot.types or clean_type in snapshot.exceptions

    def parse(self, resource_id: str) -> ParsedResourceId:
        clean_id = str(resource_id or "").strip()
        snapshot = self._load()
        return self._parse(clean_id, snapshot)

    @staticmethod
    def _parse(clean_id: str, snapshot: _Declarations) -> ParsedResourceId:
        match = snapshot.id_pattern.fullmatch(clean_id)
        if not match:
            # Existing Notice Board IDs predate unified IDs. New IDs keep
            # the twelve-digit contract; the original post identity stays.
            for kind, definition in snapshot.types.items():
                legacy = definition.get("legacy_code_pattern")
                if legacy:
                    match = re.fullmatch(rf"(?P<type>{re.escape(kind)})_(?P<code>{legacy})", clean_id)
                    if match:
                        break
        if not match:
            raise ValueError(f"invalid resource id: {clean_id!r}")
        resource_type = match.group("type")
        if resource_type not in snapshot.types:
            raise ValueError(f"unregistered resource type: {resource_type}")
        return ParsedResourceId(
            resource_id=clean_id,
            resource_type=resource_type,
            code=match.group("code"),
        )

    def validate(self, resource_id: str, resource_type: str | None = None) -> ParsedResourceId:
        clean_id = str(resource_id or "").strip()
        clean_type = str(resource_type or "").strip()
        if not clean_type:
            return self.parse(clean_id)
        snapshot = self._load()
        if clean_type == "project":
            if not clean_id or "/" in clean_id or "\x00" in clean_id:
                raise ValueError(f"invalid project id: {clean_id!r}")
            return ParsedResourceId(clean_id, clean_type, "")
        if clean_type == "user":
            if (
                not clean_id
                or "/" in clean_id
                or "\x00" in clean_id
                or any(character.isspace() for character in clean_id)
            ):
                raise ValueError(f"invalid user id: {clean_id!r}")
            return ParsedResourceId(clean_id, clean_type, "")
        if clean_type not in snapshot.types:
            raise ValueError(f"unregistered resource type: {clean_type}")
        try:
            parsed = self._parse(clean_id, snapshot)
        except ValueError:
            parsed = None
        if parsed is None or parsed.resource_type != clean_type:
            raise ValueError(
                f"resource id {clean_id!r} does not match type {clean_type!r}"
            )
        return parsed

    def new_id(
        self,
        resource_type: str,
        existing_ids: Iterable[str] = (),
        *, lifecycle_owner: str = "",
    ) -> str:
        clean_type = str(resource_type or "").strip()
        snapshot = self._load()
        if clean_type in snapshot.exceptions:
            raise ValueError(
                f"{clean_type} IDs are registered externally and cannot be generated"
            )
        if clean_type not in snapshot.types:
            raise ValueError(f"unregistered resource type: {clean_type}")
        occupied = {str(value or "").strip() for value in existing_ids}
        while True:
            candidate = f"{clean_type}_{secrets.token_hex(6)}"
            if candidate not in occupied:
                from .lifecycle import record_allocation

                record_allocation(candidate, owner_id=lifecycle_owner)
                return candidate


_REGISTRY = ResourceTypeRegistry()


def get_resource_type_registry() -> ResourceTypeRegistry:
    return _REGISTRY
