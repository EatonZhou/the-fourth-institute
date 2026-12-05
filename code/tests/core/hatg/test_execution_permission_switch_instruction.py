"""Execution settings reject the retired permission toggle before writing."""
from tests.support.isa_test_support import installed_instruction_store
from management_portal.hatg.contracts import InstructionContext, InstructionCall


def test_legacy_permission_field_is_rejected_before_execution():
    from management_common.portal.database import portal_database
    from management_portal.hatg.catalog.environment import DECLARATIONS
    from management_portal.hatg.kernel import InstructionKernel, OwnerBinding

    declaration = next(d for d in DECLARATIONS if d.name == "UpdateExecutionSettings")
    effects = []
    kernel = InstructionKernel(
        OwnerBinding(owner="lineage", handlers={declaration.name: lambda inv: effects.append(inv.arguments) or {}}),
        store=installed_instruction_store(portal_database(schema="settings_split_test")),
        catalog={declaration.name: declaration}, authorize=lambda *args: None,
    )
    result = kernel.execute(InstructionCall(declaration.name, {
        "permission_system_enabled": False, "harness_retention_days": 60,
    }), InstructionContext(caller="alice", entry="web"))
    assert result.error["code"] == "instruction.invalid_arguments"
    assert not effects
