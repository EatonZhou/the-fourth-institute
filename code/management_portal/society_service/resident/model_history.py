"""Prior model choices belong to the Resident's ordered configuration change receipts."""

FIELDS = ("model", "reasoning_effort", "service_tier")


def options(settings):
    return {key: settings.get(key) or "" for key in FIELDS}


def history(resident_id, *, cursor=None):
    from ..state_store import get_lineage_data_store
    sql = """
        SELECT cursor, payload_json->'previous_model_options' AS previous
        FROM conversation_events
        WHERE resident_id=%s AND event_type='resident.runtime_settings.changed'
          AND payload_json ? 'previous_model_options'
    """
    params = [resident_id]
    if cursor is not None:
        sql += " AND cursor=%s"
        params.append(cursor)
    with get_lineage_data_store().database.read() as c:
        rows = c.execute(sql + " ORDER BY cursor DESC LIMIT 50", params).fetchall()
    return [{"cursor": row["cursor"], "backend": row["previous"]["backend"],
             **options(row["previous"])} for row in rows]


def restore(record, cursor):
    if type(cursor) is not int or cursor < 1:
        raise ValueError("请指定有效的历史配置游标")
    rows = history(record["resident_id"], cursor=cursor)
    if not rows or rows[0]["backend"] != record["backend"] or record["backend"] == "provider_api":
        raise ValueError("没有该原生后端的历史配置")
    return options(rows[0])
