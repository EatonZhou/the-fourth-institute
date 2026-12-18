"""Live diagnostic observations, independent of publication conformance."""

from __future__ import annotations

from management_common.tasks.schema import ACTIVE, schema_name, task_table
from management_common.portal.database import _database_schema, portal_database
from management_common.tasks.kinds import policies, SERVICES
from management_common.terminal_status import TERMINAL_STATUS_SQL
from scripts.portal_partial_index_audit import (
    compare_read_paths,
    index_catalog,
    statement_statistics,
)


# Use schema-qualified relations throughout: domain stores can share a connection
# and test installations may prefix every schema.
def work_queries():
    society, agent, directory = (
        f'"{_database_schema(schema)}"' for schema in ("society", "agent", "directory_lifecycle")
    )
    cutoff = "(CURRENT_TIMESTAMP - INTERVAL '1 day')"
    from management_common.state.deletions import table as deleted_identities

    workbenches = f'"{_database_schema("workbenches")}"'
    from management_portal.execution.providers.catalog import AGENT_PROVIDERS
    implicit = ",".join("'" + name.replace("'", "''") + "'" for name in AGENT_PROVIDERS
                        if AGENT_PROVIDERS.declaration(name).implicit_account_route)
    queries = {
        "society.residents_missing_route": f"""
            SELECT count(*) FROM {society}.residents WHERE coalesce(backend_route_id,'') !~ '[^[:space:]]'
              AND coalesce(backend,'')<>'' AND backend<>ALL(ARRAY[{implicit}]::text[])""",
        "society.delivery_without_input": f"""
            SELECT count(*) FROM {society}.lineage_program_work p
            WHERE p.collection='delivery_profiles' AND NOT EXISTS
            (SELECT FROM {society}.conversation_input_states i WHERE i.message_id=p.key)""",
        "wall.read_state_without_project": f"""
            SELECT count(*) FROM "{_database_schema('portal_ui')}".conversation_states s
            WHERE left(s.conversation_key,5)='wall:' AND NOT EXISTS
              (SELECT FROM "{_database_schema('portal_wall')}".wall_projects w WHERE w.id=substr(s.conversation_key,6))
            AND NOT EXISTS (SELECT FROM {deleted_identities()} d
                WHERE d.kind='wall' AND d.resource_id=substr(s.conversation_key,6))""",
        "wall.jobs_on_deleted_objects": f"""
            SELECT count(*) FROM "{_database_schema('portal_wall')}".wall_jobs j WHERE EXISTS (
                SELECT FROM {deleted_identities()} d WHERE (d.kind='resident' AND d.resource_id=j.resident_id)
                OR (d.kind='lineage' AND d.resource_id=j.lineage_id))""",
        "workbenches.generation_target_unknown": f"""
            SELECT count(*) FROM {workbenches}.generations g
            WHERE g.workbench_id <> '' AND NOT EXISTS (
                SELECT FROM {workbenches}.apps a WHERE a.id=g.workbench_id)
              AND NOT EXISTS (SELECT FROM {deleted_identities()} d
                WHERE d.kind='workbench' AND d.resource_id=g.workbench_id)""",
        "society.missing_event_source": f"""
            SELECT count(*) FROM {society}.lineage_program_work w
            WHERE w.collection='event_sources' AND NOT EXISTS (
                SELECT FROM {society}.lineage_nodes n WHERE n.node_id=w.key AND n.lineage_id=w.lineage_id)
              AND NOT EXISTS (SELECT FROM {deleted_identities()} d WHERE d.resource_id=w.key)""",
        "society.closed_stewards_with_duty": f"""
            SELECT count(*) FROM {society}.family_residents f JOIN {society}.residents r USING(resident_id)
            WHERE f.role='steward' AND r.intake_open IS FALSE AND EXISTS (
                SELECT FROM {task_table()} t WHERE t.subject=f.family_id AND t.state='queued'
                AND t.kind='society.family_input_duty')""",
        "society.queued_outside_mailbox": f"""
            SELECT count(*) FROM {society}.conversation_input_states i
            WHERE i.state='queued'
              AND NOT EXISTS (SELECT FROM {society}.resident_mailbox m
                  WHERE (m.resident_id,m.message_id)=(i.resident_id,i.message_id))
              AND NOT EXISTS (SELECT FROM {society}.conversation_input_states g
                  WHERE (g.resident_id,g.message_id)=(i.resident_id,i.group_id)
                    AND (g.state='running' OR (g.state='queued' AND EXISTS (
                        SELECT FROM {society}.resident_mailbox parent
                        WHERE (parent.resident_id,parent.message_id)=(g.resident_id,g.message_id)))))""",
        "society.running_after_execution_end": f"""
            SELECT count(*) FROM {society}.conversation_input_states i
            JOIN LATERAL (
                SELECT e.status,e.finished_at FROM {agent}.execution_inputs input
                JOIN {agent}.executions e USING(execution_id)
                WHERE input.message_id=i.message_id AND e.agent_id=i.resident_id
                ORDER BY e.created_at DESC,e.execution_id DESC LIMIT 1
            ) latest ON true
            WHERE i.state='running' AND latest.status IN {TERMINAL_STATUS_SQL}
              AND latest.finished_at>=i.updated_at AND latest.finished_at < {cutoff}
              AND NOT EXISTS (SELECT FROM {society}.resident_execution_work w
                  WHERE (w.resident_id,w.input_message_id)=(i.resident_id,i.message_id))
              AND NOT EXISTS (SELECT FROM {society}.resident_mailbox m
                  WHERE (m.resident_id,m.message_id)=(i.resident_id,i.message_id))""",
        "society.deliveries_on_deleted_wires": f"""
            SELECT count(*) FROM {society}.lineage_program_work d
            LEFT JOIN {society}.lineage_edges w ON (w.lineage_id,w.edge_id)=(d.lineage_id,d.key)
            LEFT JOIN {deleted_identities()} removed ON removed.kind='edge' AND removed.resource_id=d.key
            WHERE d.collection='event_wires' AND w.edge_id IS NULL
              AND (removed.deleted_at < {cutoff} OR (d.payload->>'queued_at')::timestamptz < {cutoff})""",
        "society.claimed_deliveries_without_attempt": f"""
            SELECT count(*) FROM {society}.lineage_program_work
            WHERE collection='event_wires' AND secondary<>'' AND (payload->>'queued_at')::timestamptz < {cutoff}
              AND coalesce((payload->>'attempt_count')::integer,0)=0""",
        "society.closed_checkpoints_on_active_paths": f"""
            SELECT count(*) FROM {society}.trigger_path_work w JOIN {society}.trigger_paths p USING(trigger_path_id)
            WHERE p.status='active' AND (w.checkpoint_json->>'closed'='true' OR (
                w.checkpoint_json->>'dispatch_done'='true' AND w.checkpoint_json->'deliveries'='{{}}'::jsonb
                AND NOT EXISTS (SELECT FROM jsonb_each(w.checkpoint_json->'steps') step
                                WHERE step.value->>'status' IN ('pending','running','waiting'))))""",
        "society.unreviewed_wire_deliveries": f"""
            SELECT count(*) FROM {society}.instruction_executions
            WHERE instruction='DeliverMessage' AND starts_with(request_key, 'lineage-delivery:')
              AND status='failed' AND error_json->>'commit_state'='unknown'
              AND coalesce(error_json#>>'{{details,requires_resolution}}','false')<>'true'""",
        "society.active_paths_without_open_steps": f"""
            SELECT count(*) FROM {society}.trigger_paths p
            WHERE p.status='active' AND p.occurred_at < {cutoff}
              AND NOT EXISTS (SELECT FROM {society}.trigger_path_steps s
                  WHERE s.trigger_path_id=p.trigger_path_id AND
                    (s.finished_at IS NULL OR s.finished_at >= {cutoff}))""",
        "agent.excess_open_input_bindings": f"""
            SELECT greatest(0,(SELECT count(*) FROM {agent}.agent_operations WHERE kind='open_input_binding')
              - (SELECT count(*) FROM {society}.conversation_input_states WHERE state IN ('queued','running')))""",
    }
    queries["society.queued_without_mailbox_or_active_group"] = (
        queries["society.queued_outside_mailbox"] + f" AND i.updated_at < {cutoff}")
    # A legacy creation can acquire its new timestamp during schema installation.
    # An older path reservation still proves that creation was already pending.
    open_creations = f"FROM {directory}.resource_creations c WHERE NOT c.completed AND NOT c.aborted"
    reservations = f"FROM {directory}.path_reservations r WHERE r.operation_id=c.operation_id"
    queries["directory_lifecycle.resource_creations"] = (
        f"SELECT count(*) {open_creations} AND (c.created_at < {cutoff} OR "
        f"EXISTS (SELECT {reservations} AND r.created_at < {cutoff}))"
    )
    queries["directory_lifecycle.resource_creations_age_unknown"] = (
        f"SELECT count(*) {open_creations} AND c.created_at IS NULL "
        f"AND NOT EXISTS (SELECT {reservations} AND r.created_at IS NOT NULL)"
    )
    return queries


def followup_queries():
    registry = f'"{_database_schema("resource_registry")}"'
    receipts = f'"{_database_schema("instruction_receipts")}".instruction_executions'
    tasks = task_table()
    scanner = f'"{schema_name()}".scanner'
    # Only compile-time declaration names enter these VALUES clauses.
    kinds = ",".join("('" + k.replace("'", "''") + "')" for k in sorted(policies()))
    owners = ",".join("('" + o + "')" for o in SERVICES)
    return {
        "business_tasks.deadline_before_creation": f"SELECT count(*) FROM {tasks} WHERE deadline_at < created_at",
        "business_tasks.undeclared_kinds": f"""
            SELECT coalesce(jsonb_agg(x ORDER BY x.kind),'[]') FROM (
                SELECT kind,count(*) AS affected FROM {tasks}
                WHERE kind NOT IN (VALUES {kinds}) AND state IN {ACTIVE} GROUP BY kind
            ) x""",
        "business_tasks.scanners": f"""
            SELECT jsonb_agg(to_jsonb(x) ORDER BY x.owner_service) FROM (
                SELECT o.owner_service,coalesce(s.lease_until>now(),false) AS leased,
                       s.lease_until,extract(epoch FROM now()-oldest.due_at) AS oldest_wait_seconds
                FROM (VALUES {owners}) o(owner_service)
                LEFT JOIN {scanner} s USING (owner_service)
                LEFT JOIN LATERAL (SELECT min(t.next_attempt_at) AS due_at FROM {tasks} t
                    WHERE t.owner_service=o.owner_service AND t.next_attempt_at<=now()
                      AND (t.lease_until IS NULL OR t.lease_until<=now()) AND t.state IN {ACTIVE}
                ) oldest ON true
            ) x""",
        "business_tasks.expired_by_kind": f"""
            SELECT coalesce(jsonb_agg(to_jsonb(t) ORDER BY owner_service,kind), '[]') FROM (
                SELECT owner_service,kind, count(*) AS affected,
                    count(*) FILTER (WHERE lease_until <= now()) AS expired_lease,
                    count(*) FILTER (WHERE deadline_at <= now()) AS past_deadline
                FROM {tasks} WHERE state IN {ACTIVE}
                    AND (lease_until <= now() OR deadline_at <= now()) GROUP BY owner_service,kind
            ) t""",
        "resource_registry.unconfirmed_changes": f"""
            SELECT count(*) FROM {registry}.content_changes c
            WHERE (c.payload->>'created_at')::timestamptz < now() - interval '1 day'""",
        "resource_registry.projection_release_wait": f"""
            SELECT jsonb_build_object(
                'pending',count(*), 'missing_enqueue_time',count(*)-count(enqueued_at),
                'oldest_wait_seconds',CASE WHEN count(*)=count(enqueued_at)
                    THEN extract(epoch FROM now()-min(enqueued_at)) END,
                'unavailable',CASE WHEN count(*)>count(enqueued_at)
                    THEN 'missing_enqueue_time' END)
            FROM (SELECT (document_json->>'enqueued_at')::timestamptz AS enqueued_at
                  FROM {registry}.projection_release_records
                  WHERE document_json->>'status' IS DISTINCT FROM 'failed') p""",
        "instruction_receipts.unknown": f"""
            SELECT jsonb_build_object('count', count(*), 'receipts',
                coalesce(jsonb_agg(to_jsonb(r) ORDER BY service, instruction_id),'[]')) FROM (
                SELECT service,instruction,instruction_id FROM {receipts}
                WHERE error_json->>'commit_state'='unknown'
            ) r""",
    }


def observe_database(repo):
    counts, followup, unavailable = {}, {}, {}
    indexes, names, stats = [], {}, {}
    state_protocol = {}
    try:
        from psycopg import Error as DatabaseError

        with portal_database(schema="society").readonly_snapshot() as connection:
            observed_at = connection.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0].isoformat()
            import management_portal  # assemble the installed feature declarations
            from management_common.state.audit import catalog_report, source_report
            from management_common.state.catalog import declarations
            try:
                with connection.raw.transaction():
                    entries = declarations()
                    state_protocol = catalog_report(connection, entries)
            except (DatabaseError, ValueError) as exc:
                unavailable["state_protocol"] = str(exc)
            for queries, results in ((work_queries(), counts), (followup_queries(), followup)):
                for metric, query in queries.items():
                    try:
                        # A failed observation rolls back only its own savepoint.
                        with connection.raw.transaction():
                            results[metric] = connection.execute(query).fetchone()[0]
                    except DatabaseError as exc:
                        unavailable[metric] = type(exc).__name__
            try:
                with connection.raw.transaction():
                    indexes, names = index_catalog(connection)
            except (DatabaseError, OSError) as exc:
                unavailable["partial_indexes"] = type(exc).__name__
            try:
                with connection.raw.transaction():
                    stats = statement_statistics(connection)
            except (DatabaseError, OSError) as exc:
                stats = {"unavailable": type(exc).__name__}
    except Exception as exc:  # noqa: BLE001 - live diagnostics never decide conformance
        return {"unavailable": type(exc).__name__}

    result = {
        "source_commit": repo.commit or None,
        "observed_at": observed_at,
        "age_hours": 24,
        "counts": counts,
        "followup_work": followup,
        "unavailable": unavailable,
    }
    if "state_protocol" not in unavailable:
        state_protocol.update(source_report(repo, entries, state_protocol["undeclared_tables"]))
        result["state_protocol"] = state_protocol
    if "partial_indexes" not in unavailable:
        try:
            result["partial_indexes"] = compare_read_paths(repo, indexes, names, stats)
        except Exception as exc:  # noqa: BLE001 - keep work counts if source inspection fails
            result["unavailable"]["source_scan"] = type(exc).__name__
            result["partial_indexes"] = {"indexes": indexes}
    return result
