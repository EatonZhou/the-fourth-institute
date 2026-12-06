"""Family relay rows are purged with their owner and its deletion record."""

import pytest

from management_common.json_columns import json_text
from management_portal.society_service.family import relay_storage
from management_portal.society_service.state_store import get_lineage_data_store
from tests.support.resident_execution_test_support import (
    input_delivery,
    resident_record,
)  # noqa: F401




@pytest.mark.parametrize("scope", ["resident", "lineage"])
def test_purge_clears_owned_rows(input_delivery, scope):
    store = get_lineage_data_store()
    owner, lineage = input_delivery["resident_id"], input_delivery["lineage_id"]
    store.family_relays.register_continue(lineage, owner, "m")
    with store.database.transaction() as c:
        c.execute(
            "INSERT INTO family_chat_inputs(facade_id,message_id,solo_member_id) VALUES(%s,'m',%s)",
            (owner, owner),
        )
        if scope == "lineage":
            relay_storage.purge_lineage(c, lineage)
        else:
            relay_storage.purge_resident(c, owner)
        assert not c.execute(
            "SELECT 1 FROM family_chat_inputs WHERE facade_id=%s", (owner,)
        ).fetchone()
    assert not store.family_relays.get(lineage, owner)


def test_family_deletion_record_is_purged_only_after_its_publication(input_delivery):
    from management_portal.society_service.family import storage

    store = get_lineage_data_store()
    lineage = input_delivery["lineage_id"]
    rid = "family_123456789abc"
    with store.database.transaction() as c:
        c.execute(
            """INSERT INTO families(family_id,lineage_id,title,goal,resource_id,created_at,updated_at)
               VALUES('fbi_retired',%s,'gone','',%s,now(),now())""", (lineage, rid))
        from management_common.state import deletions
        # The live row and its durable deletion evidence change in the same commit.
        storage.store_program(c, lineage, {}, "2026-01-01T00:00:00Z", actor="CASE-A")
        receipt = deletions.get(c, "family", rid)
        assert receipt["parent_id"] == lineage and receipt["deleted_by"] == "CASE-A"
        assert not c.execute("SELECT 1 FROM families WHERE resource_id=%s", (rid,)).fetchone()
    with store.database.transaction() as c:
        storage.store_program(c, lineage, {}, "2026-01-02T00:00:00Z", actor="CASE-B")
        assert deletions.get(c, "family", rid) == receipt
