from __future__ import annotations

from management_common.agent_data_schema import AGENT_DATA_SCHEMA
from management_common.portal.database import portal_database


RUNTIME_STATUS_SCHEMA = "tfi.portal-runtime-status.v1"


def _actual_agent_data_schema() -> str:
    database = portal_database(schema="agent")
    with database.read() as connection:
        exists = connection.execute(
            "SELECT to_regclass(current_schema() || '.agent_store_meta') AS table_name"
        ).fetchone()["table_name"]
        if not exists:
            return ""
        row = connection.execute(
            "SELECT value FROM agent_store_meta WHERE key = 'schema'"
        ).fetchone()
    return str(row[0] if row else "").strip()


def portal_runtime_status(
    expected_agent_data_schema: str | None = None,
) -> dict:
    """Report whether the database probe succeeded, with the marker as metadata."""
    expected = str(expected_agent_data_schema or AGENT_DATA_SCHEMA).strip()
    try:
        actual = _actual_agent_data_schema()
    except Exception as exc:
        return {
            "schema": RUNTIME_STATUS_SCHEMA,
            "ok": False,
            "ready": False,
            "state": "unavailable",
            "code": "agent_data_schema_unreadable",
            "terminal": False,
            "retryable": True,
            "title": "数据库状态暂时不可用",
            "message": "暂时无法读取 AgentData 数据库。Portal 将继续重试。",
            "agent_data": {"expected_schema": expected, "actual_schema": ""},
            "detail": str(exc),
        }

    return {
        "schema": RUNTIME_STATUS_SCHEMA,
        "ok": True,
        "ready": True,
        "state": "ready",
        "code": "",
        "terminal": False,
        "retryable": False,
        "title": "Portal 数据库已就绪",
        "message": "AgentData 数据库读取成功。",
        "agent_data": {"expected_schema": expected, "actual_schema": actual},
    }
