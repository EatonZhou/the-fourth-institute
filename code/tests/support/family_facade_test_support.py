"""Shared test fixtures for family facade."""

from __future__ import annotations
from tests.support.family_test_support import set_role
import pytest
from management_portal.society_service.resident import record_domain as resident_record_domain
from management_portal.society_service.resident.record_domain import find_resident as _find_resident
from tests.support.resident_execution_test_support import input_delivery, resident_record  # noqa: F401


MEMBER = "resident_bbbbbbbbbbbb"


def _register_test_member(facade, title):
    from management_portal.society_service.resident import lineage as resident_lineage
    from management_portal.society_service.state_store import get_lineage_data_store
    from tests.support.society_service_test_support import publish_registered_lineage_members

    lineage = get_lineage_data_store().lineage_definition(resident_lineage.lineage_id(facade))
    publish_registered_lineage_members({
        **lineage,
        "created_at": "2026-10-05T00:00:00Z", "updated_at": "2026-10-05T00:00:00Z",
        "nodes": [{"id": MEMBER, "title": title}],
    }, actor="CASE-A")
    member = _find_resident(MEMBER)
    member["title"] = title
    resident_record_domain.save_resident_record(member, commit_configuration=True)


@pytest.fixture
def facade(input_delivery):
    resident_id = input_delivery["resident_id"]
    set_role(resident_id, family_id="fbi_family0001", actor="CASE-A")
    from tests.support.isa_test_support import ok

    facade = _find_resident(resident_id)
    _register_test_member(facade, "Member")
    ok("UpdateFacadeMembers", {"resident_id": resident_id, "member_ids": [MEMBER]}, actor="CASE-A")
    return facade


def _upload(name: str, media_type: str, data: bytes, owner: str = "CASE-A") -> str:
    """A finished Chat attachment, uploaded the way the composer uploads it."""

    from management_portal.hatg import catalog
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    from management_portal.hatg.kernel import Invocation
    from management_portal.resources import isa as resource_isa

    arguments = {"purpose": "conversation_attachment", "file_name": name, "media_type": media_type, "size": len(data)}
    invocation = Invocation(catalog.declaration("CreateUpload"), InstructionCall(instruction="CreateUpload", arguments=arguments),
                            InstructionContext(caller=owner, entry="web"), "inst_res_00000000000000000000")
    upload_id = resource_isa.create_upload(invocation)["upload_id"]
    resource_isa.complete_upload(upload_id, data, actor=owner)
    return upload_id
