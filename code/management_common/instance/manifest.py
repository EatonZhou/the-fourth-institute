"""Instance identity, configuration and file locations.

Only instance.json defines an instance. Callers select it explicitly, by root or
PORTAL_INSTANCE_ROOT. This module does not discover an instance from source, cwd,
HOME, service environment overrides or historical configuration files.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
import ipaddress
import json
import os
from pathlib import Path
import re
from stat import S_ISREG
from typing import Any

from ..service.components import is_builtin

SCHEMA = "tfi.instance"
AREAS = ("projects", "lineages", "skills", "papers", "uploads", "features", "provider-state")
FIXED_DIRECTORIES = ("secrets", "database", "cache", "runtime")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")


def absolute_path(value: str | Path) -> Path:
    """Require a canonical absolute location, including for not-yet-created files."""
    if not isinstance(value, (str, Path)) or not str(value) or '\0' in str(value):
        raise ValueError("Expected a canonical absolute path")
    path = Path(value)
    # Stored host references use forward slashes on every platform. Accept
    # either canonical spelling while still rejecting normalized aliases.
    if not path.is_absolute() or str(value) not in (str(path), path.as_posix()) or path.resolve() != path:
        raise ValueError("Path must be absolute and canonical, without symbolic links")
    if os.name == 'nt' and path.parts[1:]:
        from ..secure_paths import relative_parts
        relative_parts('/'.join(path.parts[1:]))
    return path


def overlaps(first: Path, second: Path) -> bool:
    return first.is_relative_to(second) or second.is_relative_to(first)


def _object(value: Any, label: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
        raise ValueError(f"{label} must be nonempty text")
    return value


@dataclass(frozen=True)
class InstanceManifest:
    root: Path
    document: dict

    @property
    def name(self) -> str:
        return self.document["name"]

    @property
    def instance_id(self) -> str:
        return self.document["instance_id"]

    @property
    def deployments(self) -> dict:
        return self.document["deployments"]

    @property
    def development_enabled(self) -> bool:
        return 'dev' in self.deployments

    @property
    def shared_deployment(self) -> str:
        return 'dev' if self.development_enabled else 'release'

    @property
    def web_bind(self) -> str:
        return '127.0.0.1' if self.development_enabled else self.document['network']['bind']

    def with_development(self, release_code: Path, dev_code: Path,
                         release_port: int, dev_port: int) -> InstanceManifest:
        """Attach the development worktree and gateway to this release instance."""
        document = deepcopy(self.document)
        document['deployments']['release'].update(code_root=str(release_code), web_port=release_port)
        document['deployments']['dev'] = {'kind': 'dev', 'code_root': str(dev_code), 'web_port': dev_port}
        components = document['services']['components']
        for name in ('dev-web', 'gateway'):
            if name not in components:
                components.append(name)
        return validate(self.root, document)

    @property
    def service_prefix(self) -> str:
        return self.document["services"]["prefix"]

    def service_name(self, component: str) -> str:
        if component not in self.document["services"]["components"]:
            raise ValueError(f"Service component {component!r} is not registered in this instance")
        return f"{self.service_prefix}-{component}"

    def directory(self, name: str) -> Path:
        if name not in FIXED_DIRECTORIES:
            raise KeyError(name)
        return self.root / name

    def area(self, name: str) -> Path:
        if name not in AREAS:
            raise KeyError(name)
        return Path(self.document.get("areas", {}).get(name, self.root / "data" / name))

    def code_root(self, deployment: str | None = None) -> Path:
        # Shared services run the Dev source when this instance has one.
        selected = deployment or self.shared_deployment
        return Path(self.deployments[selected]["code_root"])

    def service_code(self, component: str) -> Path:
        validate_service(self, component)
        # Deployment names select listeners and runtime state, not Python
        # package ownership. Every process uses the same complete source tree.
        return self.code_root()

    def service_program(self, component: str) -> dict | None:
        self.service_name(component)
        programs = self.document['services'].get('programs', {})
        if component not in programs:
            return None
        try:
            program = _object(programs[component], 'service program')
            if set(program) != {'entrypoint', 'arguments', 'working_directory'}:
                raise ValueError('Service program requires entrypoint, arguments and working_directory')
            for key in ('entrypoint', 'working_directory'):
                reference = program[key]
                if self.reference(self.resolve(reference)) != reference:
                    raise ValueError('Program locations inside areas must use area references')
            if not isinstance(program['arguments'], list) or any(
                    not isinstance(arg, str) or '\0' in arg for arg in program['arguments']):
                raise ValueError('Service program arguments must be a list of strings')
            return program
        except ValueError as exc:
            raise ValueError(f'Service {component!r}: {exc}') from exc

    def service_environment(self, component: str) -> dict[str, str]:
        validate_service(self, component)
        result = {"PORTAL_INSTANCE_ROOT": str(self.root)}
        additions = self.document['services'].get('path_prefixes', {}).get(component, [])
        if additions:
            # Native definitions must not vary with the launching AMA/shell's
            # PATH. Extra host tools are explicit prefixes, followed by the
            # platform baseline; code-managed tools use their owned paths.
            result['PATH'] = os.pathsep.join([*additions, os.defpath])
        if component in {"web", "dev-web"}:
            deployment = "dev" if component == "dev-web" else "release"
            if deployment not in self.deployments:
                raise ValueError("Web deployment is not registered in this instance")
            result["PORTAL_DEPLOYMENT"] = deployment
        return result

    def internal_web_origin(self) -> str:
        """Resident ISA clients use the Web matching the shared backend code."""
        selected = self.shared_deployment
        bind = ipaddress.ip_address(self.web_bind)
        host = ('::1' if bind.version == 6 else '127.0.0.1') if bind.is_unspecified else str(bind)
        if ':' in host:
            host = '[' + host + ']'
        return f"http://{host}:{self.deployments[selected]['web_port']}"

    def listener(self, component: str) -> dict:
        self.service_name(component)
        try:
            listeners = self.document['network'].get('listeners', {})
            listener = _validate_listener(listeners[component])
            other_ports = _core_ports(self.document)
            for other, value in listeners.items():
                if other == component:
                    continue
                try:
                    other_ports.append(_validate_listener(value)['port'])
                except ValueError:
                    continue  # An unrelated invalid listener cannot supply a port.
            if listener['port'] in other_ports:
                raise ValueError('Instance ports must be distinct nonprivileged port numbers')
            return listener
        except KeyError:
            raise ValueError(f'Service {component!r}: configure the registered service listener in the instance manifest') from None
        except ValueError as exc:
            raise ValueError(f'Service {component!r}: {exc}') from exc

    def service_origin(self, component: str) -> str:
        listener = self.listener(component)
        bind = ipaddress.ip_address(listener['bind'])
        host = ('::1' if bind.version == 6 else '127.0.0.1') if bind.is_unspecified else str(bind)
        if ':' in host:
            host = '[' + host + ']'
        return f"http://{host}:{listener['port']}"

    def deployment_runtime(self, deployment: str) -> Path:
        if deployment not in self.deployments:
            raise ValueError("Deployment is not registered in this instance")
        return self.directory("runtime") / "deployments" / deployment

    def hdd_roots(self) -> dict[str, Path]:
        roots = {}
        for row in self.document["dependencies"].get("disk_resources", []):
            key = row.get("resource_id", "")
            if not isinstance(key, str) or not key.startswith("hdd_"):
                continue
            paths = row.get("paths", [])
            if row.get("kind") != "local" or len(paths) != 1 or key in roots or not _NAME.fullmatch(key):
                raise ValueError("An HDD root requires a unique ID and one local path")
            roots[key] = absolute_path(paths[0])
        return roots

    def resolve(self, reference: str) -> Path:
        """Resolve an area reference or a canonical host path; reject escapes."""
        if not isinstance(reference, str):
            raise ValueError("File reference must be text")
        area, separator, relative = reference.partition(":")
        if separator and area.startswith("hdd_"):
            from ..secure_paths import relative_parts
            root = self.hdd_roots().get(area)
            if root is None:
                raise ValueError("Unknown HDD root")
            return absolute_path(root.joinpath(*relative_parts(relative))) if relative else root
        if separator and area in AREAS:
            from ..secure_paths import relative_parts
            parts = relative_parts(relative) if relative else ()
            root = self.area(area)
            result = root.joinpath(*parts).resolve()
            if not result.is_relative_to(root):
                raise ValueError("Area reference escapes through a symbolic link")
            return result
        return absolute_path(reference)

    def reference(self, path: str | Path) -> str:
        """Encode an existing or prospective file, without changing its ownership."""
        canonical = absolute_path(path)
        for area in AREAS:
            root = self.area(area)
            if canonical.is_relative_to(root):
                relative = canonical.relative_to(root).as_posix()
                return area + ":" + ("" if relative == "." else relative)
        if canonical.is_relative_to(self.root):
            raise ValueError("Only area files may be registered as instance content")
        # Registered locations use the same separator on every platform, as do
        # area references and the database's descendant-prefix comparisons.
        return canonical.as_posix()

    def site_settings(self) -> dict:
        return deepcopy(self._site_document())

    def site_setting(self, key: str, default=None):
        """Project one setting without copying other features' configuration."""
        return deepcopy(self._site_document().get(key, default))

    def _site_document(self) -> dict:
        path = self.root / "site.json"
        for _ in range(3):
            info = path.lstat()
            if not S_ISREG(info.st_mode):
                raise ValueError("Site settings must be a regular file, not a symbolic link")
            try:
                return _site_settings(path, _site_stamp(info))
            except _SiteChanged:
                continue
        raise ValueError("Site settings changed while reading")


class _SiteChanged(Exception):
    """Retry without caching an unstable observation."""


def _site_stamp(info):
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size


@lru_cache(maxsize=4)
def _site_settings(path: Path, stamp: tuple[int, ...]) -> dict:
    # Never associate new settings with an old stamp during atomic replacement.
    with open(path, encoding="utf-8", opener=_open_site) as source:
        if _site_stamp(os.fstat(source.fileno())) != stamp:
            raise _SiteChanged
        data = source.read()
        if _site_stamp(os.fstat(source.fileno())) != stamp:
            raise _SiteChanged
    return _object(json.loads(data), "site.json")


def _open_site(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def _core_ports(document: dict) -> list[int]:
    network = document['network']
    deployments = document['deployments']
    ports = [entry['web_port'] for entry in deployments.values()]
    ports += [network['postgres_port'], network['nats_port']]
    if len(deployments) > 1 or network['entry_port'] != deployments['release']['web_port']:
        ports.append(network['entry_port'])
    return ports


def _validate_listener(value: Any) -> dict:
    listener = _object(value, 'service listener')
    if set(listener) != {'bind', 'port'}:
        raise ValueError('Service listener requires bind and port')
    if not isinstance(listener['bind'], str):
        raise ValueError('Service listener bind must be an IP address')
    ipaddress.ip_address(listener['bind'])
    if type(listener['port']) is not int or not 1024 <= listener['port'] <= 65535:
        raise ValueError('Service listener requires a nonprivileged port number')
    return listener


_PATH_DEPENDENCIES = frozenset({
    "rclone", "colab_cli", "direct_rclone_program", "drive_archive",
    "direct_drive_quota_launcher", "drive_login_config",
})


def validate_core(root: str | Path, document: dict) -> InstanceManifest:
    """Validate shared identity, deployments and storage, independently of services.

    Service maps must be objects, but their entries belong to their respective
    service. Reading a cache path must not validate an unrelated service program.
    """
    root = absolute_path(root)
    doc = _object(document, "instance.json")
    required = {"instance_id", "name", "created_at", "deployments", "network", "services", "dependencies"}
    if not required <= doc.keys() or doc.keys() - required - {"areas", "schema", "seed_version"}:
        raise ValueError("Instance manifest has missing or unknown fields")
    # Runtime compatibility follows the configuration consumed below. Format
    # labels and the original seed's identity are metadata, not startup gates.
    # Offline seed repair verifies its provenance at the repair boundary.
    for field in ("instance_id", "name", "created_at"):
        _text(doc[field], field)
    if not _NAME.fullmatch(doc["name"]):
        raise ValueError("Invalid instance name")
    deployments = _object(doc["deployments"], "deployments")
    if "release" not in deployments or deployments.keys() - {"release", "dev"}:
        raise ValueError("An instance requires Release and optionally Dev")
    code_roots = []
    for name, deployment in deployments.items():
        entry = _object(deployment, "deployment")
        if set(entry) != {"kind", "code_root", "web_port"} or entry["kind"] != name:
            raise ValueError("Invalid deployment definition")
        code = absolute_path(entry["code_root"])
        if overlaps(root, code.parent):
            raise ValueError("Instance root must be outside the code directory")
        code_roots.append(code.parent)
    network = _object(doc["network"], "network")
    required_network = {"bind", "entry_port", "postgres_port", "nats_port"}
    if not required_network <= network.keys() or network.keys() - required_network - {'listeners'}:
        raise ValueError("Invalid network definition")
    ipaddress.ip_address(network["bind"])
    _object(network.get('listeners', {}), 'service listeners')
    # A single deployment may itself serve the public entry; a gateway uses a
    # separate port and must be a managed component.
    ports = _core_ports(doc)
    if any(type(p) is not int or not 1024 <= p <= 65535 for p in ports) or len(set(ports)) != len(ports):
        raise ValueError("Instance ports must be distinct nonprivileged port numbers")
    services = _object(doc["services"], "services")
    if not {'prefix', 'components'} <= services.keys() or services.keys() - {'prefix', 'components', 'programs', 'launch_agents_directory', 'path_prefixes', 'linux_accounts'} or not re.fullmatch(r"tfi-[a-z0-9][a-z0-9-]{2,39}", services["prefix"]):
        raise ValueError("Invalid service prefix")
    if 'launch_agents_directory' in services:
        absolute_path(services['launch_agents_directory'])
    for component, prefixes in _object(services.get('path_prefixes', {}), 'service path prefixes').items():
        if component not in services['components'] or not isinstance(prefixes, list):
            raise ValueError('PATH additions require a registered service and list of directories')
        for prefix in prefixes:
            # Native tool directories may be OS-managed symlinks (TeX Live).
            if not isinstance(prefix, str) or not Path(prefix).is_absolute() or any(c in prefix for c in ('\0', '\n', os.pathsep)):
                raise ValueError('Service PATH additions must be absolute directories')
    components = services["components"]
    if (not isinstance(components, list) or not components
            or any(not isinstance(c, str) or not re.fullmatch(r"[a-z][a-z0-9-]*(?:@[A-Za-z0-9_-]+)?", c) for c in components)
            or len(set(components)) != len(components)):
        raise ValueError("Invalid service component list")
    if len(deployments) > 1 and "gateway" not in components:
        raise ValueError("Paired deployments require a managed gateway")
    _object(services.get('programs', {}), 'service programs')
    dependencies = _object(doc["dependencies"], "dependencies")
    if "postgres" not in dependencies:
        raise ValueError("Missing PostgreSQL dependency")
    postgres = _object(dependencies["postgres"], "PostgreSQL dependency")
    if set(postgres) != {"bin", "lib", "share"}:
        raise ValueError("PostgreSQL dependency requires bin, lib and share")
    for value in postgres.values():
        absolute_path(value)
    if "backup" in dependencies:
        absolute_path(dependencies["backup"])
    areas = _object(doc.get("areas", {}), "areas")
    if areas.keys() - set(AREAS):
        raise ValueError("Unknown data area")
    for value in areas.values():
        absolute_path(value)
    instance = InstanceManifest(root, doc)
    # Later releases can add dependencies with new value shapes.
    for key in _PATH_DEPENDENCIES.intersection(dependencies):
        instance.resolve(dependencies[key])
    if "disk_resources" in dependencies:
        if not isinstance(dependencies["disk_resources"], list):
            raise ValueError("Disk resources must be a list")
        for target in dependencies["disk_resources"]:
            _object(target, "disk resource")
            if "ssh_config" in target:
                instance.resolve(target["ssh_config"])
    for name in FIXED_DIRECTORIES:
        absolute_path(instance.directory(name))
    area_paths = [instance.area(area) for area in AREAS]
    for index, area in enumerate(area_paths):
        absolute_path(area)
        if any(overlaps(area, other) for other in area_paths[:index]):
            raise ValueError("Instance areas must not overlap")
        if area == root or root.is_relative_to(area):
            raise ValueError("Area cannot contain the instance root")
        if any(overlaps(area, reserved) for reserved in [*code_roots, *(root / name for name in FIXED_DIRECTORIES)]):
            raise ValueError("Area overlaps code or a reserved instance directory")
    return instance


def validate_service(instance: InstanceManifest, component: str) -> None:
    """Validate the selected service before rendering or launching it."""
    if instance.service_program(component) is None and not is_builtin(component):
        raise ValueError(f'Service {component!r}: a functional service requires a program definition')
    if component in instance.document['network'].get('listeners', {}):
        instance.listener(component)


def service_configuration_errors(instance: InstanceManifest) -> dict[str, str]:
    """Report service-local errors without invalidating the shared instance."""
    services = instance.document['services']
    components = (set(services['components']) | set(services.get('programs', {}))
                  | set(instance.document['network'].get('listeners', {})))
    errors = {}
    for component in sorted(components):
        try:
            validate_service(instance, component)
        except (ValueError, OSError) as exc:
            errors[component] = str(exc)
    return errors


def validate(root: str | Path, document: dict) -> InstanceManifest:
    """Validate the complete candidate before any configuration is committed."""
    instance = validate_core(root, document)
    if document["dependencies"].keys() - _PATH_DEPENDENCIES - {"postgres", "backup", "disk_resources"}:
        raise ValueError("Unknown instance dependency")
    from ..linux_service_accounts import validate as validate_linux_accounts
    validate_linux_accounts(instance)
    errors = service_configuration_errors(instance)
    if errors:
        raise ValueError('; '.join(errors.values()))
    return instance


def load(root: str | Path | None = None) -> InstanceManifest:
    """Read current core configuration; service access validates its own entries."""
    value = root if root is not None else os.environ.get("PORTAL_INSTANCE_ROOT")
    if not value:
        raise ValueError("Select an instance with PORTAL_INSTANCE_ROOT or --instance")
    path = absolute_path(value)
    source = path / "instance.json"
    if source.is_symlink():
        raise ValueError("Instance manifest must not be a symbolic link")
    return validate_core(path, json.loads(source.read_text(encoding="utf-8")))


@lru_cache(maxsize=4)
def _current_manifest(root: str, signature: tuple[int, ...]) -> InstanceManifest:
    # The signature identifies the manifest revision, including atomic replace.
    # Only validated configuration is reused, never resource/permission facts.
    return load(root)


def current_instance() -> InstanceManifest:
    """Reuse the selected manifest until its file revision changes.

    Runtime path projections share this cache. Configuration writes use full
    validate(); live file traversal and authorization retain their own checks.
    """
    root = os.environ.get("PORTAL_INSTANCE_ROOT") or ""
    if not root:
        return load()
    source = Path(root) / "instance.json"
    info = source.lstat()
    if not S_ISREG(info.st_mode):
        raise ValueError("Instance manifest must be a regular file, not a symbolic link")
    signature = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)
    return _current_manifest(root, signature)


def instance_runtime_root() -> Path:
    return current_instance().directory("runtime")


def instance_secrets_root() -> Path:
    return current_instance().directory("secrets")
