from management_portal.hatg.catalog import instruction_catalog
from management_portal.hatg.contracts import InstructionContext
from management_portal.hatg import routing
from tests.support.permission_test_support import permissions  # noqa: F401


LINEAGE = "lineage_111111111111"
TARGET = "resident_111111111111"
OTHER = "resident_222222222222"
CALLER = "resident_333333333333"


def test_hold_schema_matches_adjacent_queue_controls(permissions):
    """Formal schema classifies every queue organizer action on its Resident."""
    assert "SetMailboxItemHeld" not in instruction_catalog()
    for name in ("MoveMailboxItems", "MergeMailboxItems",
                 "SplitMailboxItem", "InjectMailboxItem", "RequeueMessage"):
        result = routing.execute({"instruction": "GetInstructionSchema",
                                  "arguments": {"instruction": name}},
                                 InstructionContext(caller=CALLER, entry="web"))
        assert result.status == "committed", result.error
        schema = result.result["schema"]
        assert schema["mutates"] is True
        assert schema["permission"] == {"required": True, "requirements": [
            {"element": name, "argument": "resident_id", "a": "@contributor", "types": ["resident"]}]}
