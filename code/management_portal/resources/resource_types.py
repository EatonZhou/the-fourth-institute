"""Resource type declarations and deployment state, owned by ResourceService."""
from __future__ import annotations

import threading
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache
from importlib.util import find_spec
from typing import Any, Iterable

from management_common.distribution.features import included_features
from management_common.portal.database import portal_database
from management_common.resource.identity import get_resource_type_registry
from .errors import ResourceOperationError


class ResourceTypeError(ResourceOperationError):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(code, message, 409 if code == 'instruction.version_conflict' else 400, details=details)


_batch_deployment = ContextVar("resource_batch_deployment", default=None)


@contextmanager
def batch_deployment():
    """One installed-package inventory for a read, never enabled states or grants."""
    snapshot = {"units": None, "declarations": None}
    token = _batch_deployment.set(snapshot)
    try:
        yield
    finally:
        _batch_deployment.reset(token)
        snapshot.clear()


def _declarations(identity):
    snapshot = _batch_deployment.get()
    if not snapshot or identity is not get_resource_type_registry():
        return identity.declarations
    if snapshot["declarations"] is None:
        snapshot["declarations"] = identity.declarations
    return snapshot["declarations"]


def deployed_units() -> frozenset[str]:
    """Units this package ships: every provider module of the unit is present.

    A package that leaves a feature out leaves out its provider modules, so the
    unit's types are not installed. A missing provider of ``core`` or of a unit
    the package lists as included is a broken installation and fails loudly.
    """
    snapshot = _batch_deployment.get()
    if snapshot and snapshot["units"] is not None:
        return snapshot["units"]
    declarations = _declarations(get_resource_type_registry()).values()
    units = _shipped_units(tuple(sorted((str(d['unit']), str(d['provider'])) for d in declarations)),
                           tuple(included_features() or ()))
    if snapshot:
        snapshot["units"] = units
    return units


@cache
def _shipped_units(providers: tuple[tuple[str, str], ...], included: tuple[str, ...]) -> frozenset[str]:
    units = {unit for unit, _provider in providers}
    for unit, provider in providers:
        module = provider.partition(':')[0]
        if not module or unit not in units or find_spec(module) is not None:
            continue
        if unit == 'core' or unit in included:
            raise ModuleNotFoundError(f'resource provider {module!r} of unit {unit!r} is missing', name=module)
        units.discard(unit)
    return frozenset(units)


class ResourceTypeStateStore:
    def __init__(self):
        self.database = portal_database(schema='resource_registry', transaction_owner='resource_types')
        self.table = f'"{self.database.schema}".resource_type_state'
        self._ready = False
        self._lock = threading.Lock()

    def install(self):
        if self._ready:
            return
        with self._lock:
            if self._ready:
                return
            with self.database.install_schema() as connection:
                connection.execute(f"""CREATE TABLE IF NOT EXISTS {self.table} (
                    type text PRIMARY KEY, enabled boolean NOT NULL, version integer NOT NULL,
                    updated_at timestamptz NOT NULL, updated_by text NOT NULL)""")
            self._ready = True

    def rows(self, kinds: Iterable[str] | None = None) -> dict[str, dict[str, Any]]:
        query = f'SELECT * FROM {self.table}'
        params = ()
        if kinds is not None:
            query += ' WHERE type = ANY(%s)'
            params = (list(kinds),)
        with self.database.read() as connection:
            return {row['type']: dict(row) for row in connection.execute(query, params).fetchall()}

    def update(self, kind: str, enabled: bool, expected_version: int | None, actor: str) -> dict:
        with self.database.transaction() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                               (self.table + ":" + kind,))
            row = connection.execute(f'SELECT version FROM {self.table} WHERE type = %s', (kind,)).fetchone()
            current = int(row['version']) if row else 0
            if expected_version is not None and current != expected_version:
                raise ResourceTypeError(
                    'instruction.version_conflict', f'{kind}: expected version {expected_version}, current {current}',
                    details={'object_id': kind, 'expected_version': expected_version, 'current_version': current},
                )
            row = connection.execute(f'''INSERT INTO {self.table}(type, enabled, version, updated_at, updated_by)
                VALUES (%s, %s, %s, CURRENT_TIMESTAMP, %s) ON CONFLICT(type) DO UPDATE SET
                enabled=excluded.enabled, version=excluded.version,
                updated_at=excluded.updated_at, updated_by=excluded.updated_by RETURNING *''',
                (kind, enabled, current + 1, actor)).fetchone()
            return dict(row)


class ResourceTypes:
    def __init__(self, *, identity=None, store=None, units=None):
        self.identity = identity or get_resource_type_registry()
        self.store = store or ResourceTypeStateStore()
        self.units = units

    def all(self) -> dict[str, dict]:
        return self._states(self.identity.declarations, self.store.rows())

    def _states(self, declarations, rows):
        units = deployed_units() if self.units is None else self.units
        result = {}
        for kind, declaration in declarations.items():
            row = rows.get(kind, {})
            installed = declaration['unit'] in units
            enabled = installed and bool(row.get('enabled', declaration['enabled_by_default']))
            result[kind] = {**declaration, 'installed': installed, 'enabled': enabled,
                            'state': 'not_installed' if not installed else 'enabled' if enabled else 'disabled',
                            'version': int(row.get('version', 0))}
        return result

    def get(self, kind: str) -> dict:
        declaration = self.identity.declaration(kind)
        return self._states({kind: declaration}, self.store.rows([kind]))[kind]

    def enabled_types(self) -> frozenset[str]:
        declarations = _declarations(self.identity)
        states = self._states(declarations, self.store.rows())
        return frozenset(kind for kind, row in states.items() if row['enabled'])

    def require(self, kind: str, *, registration: bool = False) -> None:
        self.require_many((kind,), registration=registration)

    def require_many(self, kinds: Iterable[str], *, registration: bool = False) -> None:
        declarations = {kind: self.identity.declaration(kind) for kind in dict.fromkeys(kinds)}
        if not declarations:
            return
        units = deployed_units() if self.units is None else self.units
        # Existing resources remain resolvable when registration is disabled.
        # Only registration consumes mutable enablement state.
        rows = self.store.rows(declarations) if registration else {}
        for kind, declaration in declarations.items():
            if declaration['unit'] not in units:
                raise ResourceTypeError('resource_type.not_installed', f'{kind}: not_installed')
            if registration:
                if not rows.get(kind, {}).get('enabled', declaration['enabled_by_default']):
                    raise ResourceTypeError('resource_type.disabled', f'{kind}: disabled')
                if not declaration['registerable']:
                    raise ResourceTypeError('resource_type.not_registerable', f'{kind}: registration is disabled by declaration')

    def update(self, kind: str, enabled: bool, *, expected_version: int | None = None, actor: str) -> dict:
        self.require(kind)
        if type(enabled) is not bool or (expected_version is not None and (type(expected_version) is not int or expected_version < 0)):
            raise ValueError('enabled must be boolean; expected_version must be absent or a nonnegative integer')
        row = self.store.update(kind, enabled, expected_version, actor)
        return {'type': kind, 'enabled': enabled, 'state': 'enabled' if enabled else 'disabled', 'version': row['version']}


