from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import unquote

from .provider_registry import ProviderRegistry

from management_common.resource.identity import ParsedResourceId, ResourceTypeRegistry, get_resource_type_registry


ResolveHandler = Callable[..., dict[str, Any]]
ContentHandler = Callable[..., tuple[bytes, str, dict[str, Any]]]
QueryHandler = Callable[..., dict[str, Any]]


@dataclass(frozen=True)
class ResourceAddress:
    value: str
    identity: ParsedResourceId
    suffix: tuple[str, ...]

    @property
    def root_id(self) -> str:
        return self.identity.resource_id

    @property
    def resource_type(self) -> str:
        return self.identity.resource_type

class AddressParser:
    def __init__(self, identity: ResourceTypeRegistry) -> None:
        self.identity = identity

    def parse(self, address: str | Mapping, *, decoded: bool = False) -> ResourceAddress:
        if isinstance(address, Mapping):
            from .file_references import file_reference_parts, portable_parts

            identifier, relative = file_reference_parts(address)
            value = identifier + "/file" + ("/" + relative if relative else "")
            return ResourceAddress(value, self.identity.parse(identifier), ("file", *portable_parts(relative)))
        if not isinstance(address, str):
            raise ValueError("Resource address must be a string or file reference")
        clean_address = address if decoded else unquote(address)
        if (
            not clean_address
            or "\x00" in clean_address
            or "\n" in clean_address
            or "\r" in clean_address
        ):
            raise ValueError("invalid resource address")
        # Whitespace decorating a root ID is harmless, but decoded whitespace
        # in a file suffix is part of its name. Keep it for native validation
        # (Windows rejects trailing spaces) rather than aliasing another file.
        file_address = clean_address.lstrip().lstrip("/")
        suffix_namespace = file_address.partition("/")[2].partition("/")[0]
        clean_address = file_address.rstrip("/") if suffix_namespace == "file" else clean_address.strip().strip("/")
        root_id, separator, raw_suffix = clean_address.partition("/")
        identity = self.identity.parse(root_id)
        suffix = tuple(raw_suffix.split("/")) if separator else ()
        if any(not part for part in suffix):
            raise ValueError("resource address contains an empty segment")
        return ResourceAddress(clean_address, identity, suffix)


def parse_typed_address(address: str, resource_type: str, *, decoded: bool = False) -> ResourceAddress:
    """Domain entry point; resolver callbacks already receive a decoded value."""
    parsed = AddressParser(get_resource_type_registry()).parse(address, decoded=decoded)
    if parsed.resource_type != resource_type:
        raise ValueError(f"Expected {resource_type} address")
    return parsed


def file_relative_path(parts: tuple[str, ...] | list[str]) -> str:
    """Validate decoded slash segments without decoding literal percent names."""
    from management_common.secure_paths import relative_parts
    try:
        return "/".join(relative_parts("/".join(parts)))
    except ValueError as exc:
        raise ValueError("Resource-relative path must not escape its root or contain empty/dot segments") from exc


def contained_file_path(root: Path, parts: tuple[str, ...] | list[str]) -> tuple[str, Path]:
    """Resolve a file under its registered root; domain owners supply the root."""
    relative = file_relative_path(parts)
    root = root.resolve(strict=False)
    target = (root / relative).resolve(strict=False)
    if not target.is_relative_to(root):
        raise ValueError("Resource-relative path escapes its registered root")
    return relative, target


@dataclass(frozen=True)
class ResourceResolver:
    resolve: ResolveHandler
    read_content: ContentHandler | None = None
    read_content_range: ContentHandler | None = None
    query: QueryHandler | None = None
    list_files: QueryHandler | None = None
    reference_roots: Callable[[Any, set[str], str], AbstractContextManager] | None = None


class ResolverRegistry(ProviderRegistry):
    """Thread-safe type-to-resolver registry."""

    def register(
        self,
        resource_types: str | Iterable[str],
        resolver: ResourceResolver,
        *,
        replace: bool = False,
    ) -> None:
        values = [resource_types] if isinstance(resource_types, str) else list(resource_types)
        clean_types = tuple(dict.fromkeys(str(value or "").strip() for value in values))
        if not clean_types or any(not value for value in clean_types):
            raise ValueError("at least one resource type is required")
        self._register(clean_types, resolver, replace, "resource resolver")

    def resolver_for(self, resource_type: str) -> ResourceResolver:
        pinned = getattr(self._local, "reading", {})
        resolver = pinned.get(resource_type) or self._entries().get(resource_type)
        if resolver is None:
            raise ValueError(f"no address resolver registered for {resource_type}")
        return resolver

    @contextmanager
    def reading(self, resource_type):
        """Use the resolver that authorized this address for its subsequent byte read."""
        resolver = self.resolver_for(resource_type)
        previous = getattr(self._local, "reading", {})
        self._local.reading = {**previous, resource_type: resolver}
        try:
            yield resolver
        finally:
            self._local.reading = previous
