"""Domain failures keep their code and commit state across socket serialization.

:module: platform.core
"""
import importlib

import pytest

from management_common.operation.errors import OperationError, failure_payload
from management_portal.society_service.transport import SocietyServiceClient


@pytest.mark.parametrize("module,name,status", [
    ('management_portal.tools.application_targets', "ApplicationUnconfigured", 404),
    pytest.param("management_portal.society_service.resident.message_contract", "MessageIdentityConflict", 409,
                 id="resident_message_contract-MessageIdentityConflict-409"),
    pytest.param("management_portal.society_service.graph.runtime", "ComponentRuntimeError", 404,
                 id="component_runtime-ComponentRuntimeError-404"),
    pytest.param("management_portal.society_service.lineage.program_backlog", "EventSourcePausedError", 409,
                 id="lineage_program_backlog-EventSourcePausedError-409"),
    pytest.param("management_portal.society_service.lineage.effect_script_journal", "RecoveryPending", 409,
                 id="lineage_effect_script_journal-RecoveryPending-409"),
    pytest.param("management_portal.society_service.lineage.effect_script_journal", "ScriptChanged", 409,
                 id="lineage_effect_script_journal-ScriptChanged-409"),
])
def test_declared_domain_error_survives_transport(module, name, status):
    """领域错误经远程传输后保留错误码与提交状态"""
    cls = getattr(importlib.import_module(module), name)
    error = cls("domain detail")
    encoded = failure_payload(error)
    assert encoded["code"] == error.code
    assert encoded["http_status"] == status
    assert encoded["commit_state"] == "not_committed"
    with pytest.raises(OperationError) as caught:
        SocietyServiceClient._raise_remote_error(encoded)
    assert failure_payload(caught.value) == encoded
