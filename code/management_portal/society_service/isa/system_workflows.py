"""Administrator settings commands whose installed authority is a Lineage Event."""

from management_portal.execution.service_settings import RETENTION_DAYS, ExecutionSettings
from management_portal.hatg.contracts import invalid
from management_portal.hatg.kernel import Invocation

from ..graph import runtime as component_runtime; from .. import system_workflow_switches


def update_execution_settings(inv: Invocation) -> dict:
    changes = {field: inv.argument(field) for _option, field in system_workflow_switches.WORKFLOW_FIELDS.values()
               if field in inv.arguments}
    retention = {name: inv.argument(name) for name in RETENTION_DAYS if name in inv.arguments}
    if not changes and not retention:
        raise invalid("至少提供一项设置：model_request_timing_enabled、"
                      + "、".join(RETENTION_DAYS))
    if any(type(value) is not bool for value in changes.values()):
        raise invalid("model_request_timing_enabled 必须是布尔值")
    for name, days in retention.items():
        minimum, maximum, _default = RETENTION_DAYS[name]
        if type(days) is not int or not minimum <= days <= maximum:
            raise invalid(f"{name} 必须是 {minimum}–{maximum} 之间的整数天数")
    # Switches may still fail on an invalid Event binding; write retention after them.
    settings = component_runtime.update_settings(changes, inv.caller) if changes else None
    if retention:
        settings = ExecutionSettings().update_retention(retention)
    return {"settings": settings}


HANDLERS = {"UpdateExecutionSettings": update_execution_settings}
