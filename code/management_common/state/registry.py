"""Owner and feature contracts for durable state, change hints and distribution."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from importlib import import_module
from hashlib import blake2s
from typing import TYPE_CHECKING
import re

from management_common.portal.database import _database_schema

if TYPE_CHECKING:
    from management_common.tasks.kinds import TaskKind
    from .derived import Reference


@dataclass(frozen=True)
class Table:
    name: str
    purpose: str
    export: str
    redact: tuple[str, ...] = ()


@dataclass(frozen=True)
class DerivedRows:
    table: str
    foreign_id: str
    json_key: str = ""
    object_prefix: str = ""


@dataclass(frozen=True)
class ObjectKind:
    kind: str
    table: str
    cascade: tuple[str, ...] = ()
    explicit_delete: tuple[str, ...] = ()
    derived: tuple[DerivedRows, ...] = ()


@dataclass(frozen=True)
class Stream:
    name: str
    scope: str
    key: str
    producer: str = ""


@dataclass(frozen=True)
class StreamSource:
    stream: str
    table: str
    name: str
    events: str = "INSERT OR UPDATE OR DELETE"
    function: str = ""
    condition: str = ""
    # Inline functions are installed in the source schema with a pinned search path.
    body: str = ""
    args: tuple[str | None, ...] = ()


@dataclass(frozen=True)
class Reading:
    prefix: str
    position: str


@dataclass(frozen=True)
class Cleanup:
    kind: str
    service: str
    reference: str

    def handler(self, objects, cause):
        module, name = self.reference.split(":")
        return getattr(import_module(module), name)(objects, cause)


@dataclass(frozen=True)
class Notification:
    table: str
    domain: str
    key_column: str | tuple[str, ...] | None = None
    columns: tuple[str, ...] = ()
    revision_column: str | None = None
    maintained_by: str | None = None
    update_trigger: str | None = None
    reset_columns: tuple[str, ...] = ()


@dataclass(frozen=True)
class StateDeclaration:
    owner: str
    tables: tuple[Table, ...] = ()
    objects: tuple[ObjectKind, ...] = ()
    notifications: tuple[Notification, ...] = ()
    streams: tuple[Stream, ...] = ()
    stream_sources: tuple[StreamSource, ...] = ()
    reads: tuple[Reading, ...] = ()
    tasks: dict[str, TaskKind] = field(default_factory=dict)
    cleanups: tuple[Cleanup, ...] = ()
    references: tuple[Reference, ...] = ()


def declarations(*services):
    from management_common.feature_contributions import state_declarations
    from management_common.tasks.kinds import collect_policies
    from management_common.tasks.schema import STATE as core
    from management_common.state.changes import STATE as change_streams
    from management_common.state.reads import STATE as reading
    result = (core, change_streams, reading, *services, *state_declarations())
    from .deletions import cleanup_routes
    routes = cleanup_routes()
    # A cleanup-only feature may own no tables in this installation.
    declared_names = {entry.owner for entry in result}
    route_owners = {name.split(":")[0] for name in routes}
    result += tuple(StateDeclaration(owner) for owner in sorted(route_owners - declared_names))
    result = tuple(replace(entry, cleanups=tuple(
        route for name, route in routes.items() if name.split(":")[0] == entry.owner
    )) for entry in result)
    owners = {}
    declared_owners = set()
    for entry in result:
        if not isinstance(entry, StateDeclaration) or not entry.owner:
            raise ValueError("A state declaration requires its owner")
        if entry.owner in declared_owners:
            raise ValueError(f"Duplicate state owner {entry.owner}")
        declared_owners.add(entry.owner)
        for rel in entry.tables:
            physical_name(rel.name)
            if rel.purpose not in {"business", "runtime", "cache", "history"}:
                raise ValueError(f"Unknown table purpose for {rel.name}")
            if rel.export not in {"keep", "clear", "omit"}:
                raise ValueError(f"Missing export policy for {rel.name}")
            if rel.name in owners:
                raise ValueError(f"Duplicate table declaration for {rel.name}")
            owners[rel.name] = entry.owner
    collect_policies(result)
    for entry in result:
        for rule in (*entry.objects, *entry.notifications, *entry.references):
            if owners.get(rule.table) != entry.owner:
                raise ValueError(f"{entry.owner} does not own {rule.table}")
    streams = set()
    triggers = set()
    sourced = set()
    for entry in result:
        for stream in entry.streams:
            if stream.name in streams:
                raise ValueError(f"Duplicate stream declaration for {stream.name}")
            streams.add(stream.name)
            if stream.producer:
                sourced.add(stream.name)
        for source in entry.stream_sources:
            key = (source.table, source.name)
            if key in triggers:
                raise ValueError(f"Duplicate stream source {key}")
            triggers.add(key)
            sourced.add(source.stream)
    if streams != sourced:
        raise ValueError(f"Unmatched stream declarations or sources: {sorted(streams ^ sourced)}")
    return result


def _identifier(value):
    if not re.fullmatch("[a-z_][a-z_0-9]*", value) or len(value) > 63:
        raise ValueError(f"Invalid SQL identifier {value!r}")
    return value


def physical_name(table):
    schema, name = table.split(".")
    return _database_schema(_identifier(schema)) + "." + _identifier(name)


def trigger_names(rule):
    if rule.maintained_by:
        return tuple(_identifier(name) for name in (rule.maintained_by, rule.update_trigger) if name)
    digest = blake2s(f"{rule.table}:{rule.domain}".encode(), digest_size=8).hexdigest()
    prefix = f"notify_{digest}"
    return (prefix,) if not rule.key_column else (prefix, prefix + "_update")


def install_notifications(conn, entries):
    """Install after owner DDL. Caller controls the transaction and schema namespace."""
    rules = [rule for entry in entries for rule in entry.notifications]
    schemas = {physical_name(rule.table).split(".")[0] for rule in rules}
    for schema in sorted(schemas):
        conn.execute(f"""CREATE OR REPLACE FUNCTION "{schema}".state_notify(
                source text, domain text, object_key text, revision text DEFAULT NULL
            ) RETURNS void LANGUAGE sql AS $$
              SELECT pg_notify('tfi_changes', CASE WHEN octet_length(payload) >= 7800
                   THEN source || ':' || domain || ':*' ELSE payload END)
              FROM (SELECT concat_ws(':',source,domain,coalesce(object_key,'*'),revision) AS payload) p
            $$""")
    for rule in rules:
        schema, name = physical_name(rule.table).split(".")
        table = f'"{schema}"."{name}"'
        domain = rule.domain
        if not re.fullmatch("[a-z][a-z0-9_-]{0,62}", domain):
            raise ValueError(f"Invalid notification domain {domain!r}")
        triggers = trigger_names(rule)
        if rule.maintained_by:
            # Owner combines version advancement and state_notify in one trigger.
            continue
        base = triggers[0]
        function = f'"{schema}"."{base}_fn"'
        notify = f"""PERFORM "{schema}".state_notify(TG_TABLE_SCHEMA,'{domain}',"""
        if not rule.key_column:
            if rule.revision_column or rule.columns:
                raise ValueError("Statement hints have no row columns")
            body = notify + "'*');"
            events = [("INSERT OR UPDATE OR DELETE OR TRUNCATE", "STATEMENT", "")]
        else:
            keys = (rule.key_column,) if isinstance(rule.key_column, str) else rule.key_column
            def key_value(row):
                fields = [f'{row}."{_identifier(column)}"' for column in keys]
                if len(fields) == 1:
                    return fields[0] + "::text"
                return "json_build_array(" + ", ".join(fields) + ")::text"

            old_key, new_key = key_value("OLD"), key_value("NEW")
            changed_key = " OR ".join(
                f'OLD."{_identifier(column)}" IS DISTINCT FROM NEW."{column}"' for column in keys
            )
            if len(keys) > 1:
                changed_key = "(" + changed_key + ")"
            revision = ('NEW."' + _identifier(rule.revision_column) + '"::text'
                        if rule.revision_column else "NULL")
            columns = dict.fromkeys((*keys, *rule.columns, *rule.reset_columns))
            if rule.revision_column:
                columns[rule.revision_column] = None
            comparisons = [f'OLD."{_identifier(c)}" IS DISTINCT FROM NEW."{c}"' for c in columns]
            condition = "WHEN (" + " OR ".join(comparisons) + ")"
            reset = ""
            if rule.reset_columns:
                changed = " OR ".join(f'OLD."{_identifier(c)}" IS DISTINCT FROM NEW."{c}"'
                                      for c in rule.reset_columns)
                reset = f"\n                IF TG_OP='UPDATE' AND ({changed}) THEN {notify}'*'); RETURN NULL; END IF;"
            body = f"""IF TG_OP='DELETE' THEN
                  {notify}{old_key}); RETURN NULL;
                END IF;{reset}
                IF TG_OP='UPDATE' AND {changed_key} THEN
                  {notify}{old_key});
                END IF;
                {notify}{new_key},{revision});"""
            events = [("INSERT OR DELETE", "ROW", ""), ("UPDATE", "ROW", condition)]
        conn.execute(f"CREATE OR REPLACE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql "
                     f"AS $$ BEGIN {body} RETURN NULL; END $$")
        for trigger, (event, level, when) in zip(triggers, events):
            conn.execute(f'CREATE OR REPLACE TRIGGER "{trigger}" AFTER {event} ON {table} '
                         f'FOR EACH {level} {when} EXECUTE FUNCTION {function}()')
