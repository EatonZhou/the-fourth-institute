"""Shared test fixtures for family tasks."""

import pytest
from management_portal.society_service.resident.intake_domain import deliver_resident_message_content
from tests.support.isa_test_support import ok, run
from management_portal.society_service.family import roles as family_roles
from tests.support.family_familize_test_support import lineage, charters, future_creation_store, resident, graph  # noqa: F401


@pytest.fixture
def configured_family(lineage, charters):
    result = ok("Familize", {"lineage_id": lineage, "resident_ids": [resident(lineage, "A"), resident(lineage, "B")]})
    body = graph(lineage)
    block = next(b for b in body["function_blocks"] if b["id"] == result["function_block_id"])
    return body, block


def _task_duty(body, block, task):
    return next(d for role in family_roles.role_blocks(body, block)
                for d in family_roles.duties(body, role)
                if d['duty']['parameters'].get('family_task') == task)


def _edit_task(body, duty, **changes):
    return run('ApplyLineageChanges', {'lineage_id': body['lineage_id'],
        'function_block_id': duty['id'], 'operations': [], 'duty_changes': changes},
        version=graph(body['lineage_id'])['revision'])


def _evaluate_task_effect(script, arguments, event, *, deliver_message, context_reader=None):
    from management_portal.society_service.lineage.effect_script import CallResult, Interpreter, parse

    def execute(call):
        if call.instruction == "GetRelayContext" and context_reader:
            return CallResult(True, context_reader(call.arguments))
        assert call.instruction == "DeliverMessage"
        return CallResult(True, deliver_message(call.arguments))

    result = Interpreter(parse(script), {"arguments": arguments, "event": event}, execute).run()
    assert result.status == "succeeded", result.error
    return result.outputs
