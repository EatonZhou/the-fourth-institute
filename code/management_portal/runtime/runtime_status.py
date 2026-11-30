from __future__ import annotations

from management_common.agent_data_schema import AGENT_DATA_SCHEMA
from management_common.runtime_configuration import configuration
from management_common.service_rpc import exchange


RUNTIME_STATUS_SCHEMA = "tfi.portal-runtime-status.v1"


def _actual_agent_data_schema() -> str:
    marker = exchange("execution", (configuration().service_socket("execution"),),
                      "agent_data.schema_marker", {}, timeout=2.0, restart_wait=0)
    if not isinstance(marker, str):
        raise ValueError("ExecutionService returned an invalid AgentData schema marker")
    return marker.strip()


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
