"""Assemble and validate installed owner declarations at startup."""
from dataclasses import replace

from .registry import StateDeclaration, physical_name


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
