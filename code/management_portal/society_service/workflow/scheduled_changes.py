"""Transactional Home schedule hints for a Resident with a scheduled Invoke wire."""


NOTIFY_RESIDENT_SQL = """
        SELECT pg_notify('tfi_changes', current_schema() || ':home_scheduled:' ||
                         e.lineage_id || ':' || e.target_node_id)
        FROM lineage_edges e JOIN lineage_components c ON c.node_id=e.source_node_id
        WHERE e.target_node_id=%s AND e.edge_type='route'
          AND coalesce(nullif(e.target_port,''),'invoke')='invoke'
          AND c.config_json->>'event_type' IN ('time.reached','file.changed')
        LIMIT 1
    """


def notify_resident(connection, resident_id):
    connection.execute(NOTIFY_RESIDENT_SQL, (resident_id,))
