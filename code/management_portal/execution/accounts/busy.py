"""Live session and scheduler references to an execution account."""
def service_provider(row):
    return row["config"].get("api_id", row["account_id"]) if row["provider"] == "provider_api" else row["provider"]


_BINDINGS = """FROM provider_bindings b JOIN provider_sessions s USING(provider_session_ref)
    WHERE s.provider=%s AND s.backend_route_id=%s"""


def bound_sessions(row):
    from management_common.portal.database import portal_database
    with portal_database(schema="agent").read_current() as c:
        return [r[0] for r in c.execute("SELECT b.binding_id " + _BINDINGS,
            (service_provider(row), row["route_id"])).fetchall()]


def configured_residents(row):
    """Include saved routes even before the first provider session is opened."""
    from management_common.portal.database import portal_database
    route = service_provider(row) if row["provider"] == "provider_api" else row["route_id"]
    with portal_database(schema="society").read_current() as c:
        return [r[0] for r in c.execute("""SELECT resident_id FROM residents
            WHERE backend=%s AND backend_route_id=%s""", (row["provider"], route)).fetchall()]


def deletion_plan(row, caller):
    from management_portal.permission_system import allows_calls
    bindings = bound_sessions(row)
    resident_ids = sorted(set(configured_residents(row)) |
                          {key.removeprefix("resident:") for key in bindings if key.startswith("resident:")})
    permitted = allows_calls(caller, "RestartSession", [{"resident_id": rid} for rid in resident_ids]) if resident_ids else []
    manageable = [rid for rid, allowed in zip(resident_ids, permitted, strict=True) if allowed]
    return {"resident_ids": manageable, "resident_count": len(resident_ids),
            "unmanaged_count": len(resident_ids) - len(manageable),
            "other_sessions": sum(not key.startswith("resident:") for key in bindings),
            "execution_count": execution_count(row), "version": row["version"]}


def execution_count(row):
    from management_common.portal.database import portal_database
    provider = service_provider(row)
    with portal_database(schema="execution_runtime").read_current() as c:
        executions = c.execute("""SELECT COUNT(*) FROM executions WHERE status IN ('queued','claimed','running')
            AND request_json->>'provider'=%s
            AND COALESCE(request_json->'session'->>'backend_route_id','')=%s""",
            (provider, row["route_id"])).fetchone()[0]
    return executions


def account_busy_counts(row):
    from management_common.portal.database import portal_database
    with portal_database(schema="agent").read_current() as c:
        sessions = c.execute("SELECT COUNT(*) " + _BINDINGS, (service_provider(row), row["route_id"])).fetchone()[0]
    return {"session_count": sessions, "execution_count": execution_count(row)}
