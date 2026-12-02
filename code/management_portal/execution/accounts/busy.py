"""Live session and scheduler references to an execution account."""
def account_busy_counts(row):
    """Count real bound Provider sessions and nonterminal scheduler work."""
    from management_common.portal.database import portal_database
    provider = row["config"].get("api_id", row["account_id"]) if row["provider"] == "provider_api" else row["provider"]
    with portal_database(schema="agent").read_current() as c:
        sessions = c.execute("""SELECT COUNT(*) FROM provider_bindings b JOIN provider_sessions s
            ON s.provider_session_ref=b.provider_session_ref WHERE s.provider=%s AND s.backend_route_id=%s""",
            (provider, row["route_id"])).fetchone()[0]
    with portal_database(schema="execution_runtime").read_current() as c:
        executions = c.execute("""SELECT COUNT(*) FROM executions WHERE status IN ('queued','claimed','running')
            AND request_json->>'provider'=%s
            AND COALESCE(request_json->'session'->>'backend_route_id','')=%s""",
            (provider, row["route_id"])).fetchone()[0]
    return {"session_count": sessions, "execution_count": executions}
