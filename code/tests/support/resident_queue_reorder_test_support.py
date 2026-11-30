"""Shared test fixtures for resident queue reorder."""

from __future__ import annotations
import uuid
from management_portal.society_service.resident import execution_work as resident_execution_work, lifecycle_domain as resident_lifecycle_domain, record_domain as resident_record_domain, input_queue_domain as resident_input_queue_domain
from tests.support.cross_owner_storage_test_support import ACTOR


def _queue(team, count: int = 4) -> tuple[str, list[dict]]:
    resident_id = team.target["resident_id"]
    entries = []
    for index in range(count):
        message_id = "msg_" + uuid.uuid4().hex
        message = resident_input_queue_domain.build_message("user", message_id, ACTOR, message_id=message_id)
        if index == 0:
            resident_lifecycle_domain.append_conversation_message(resident_id, message)
        else:
            resident_lifecycle_domain.accept_resident_user_message(resident_id, message)
        entries.append({"user_message_id": message_id, "input_message": message,
                        "message": message_id, "actor": ACTOR})
    record = resident_record_domain.find_resident(resident_id)
    work = {**entries[0], "execution_id": "execution-" + uuid.uuid4().hex[:24], "queue": entries[1:]}
    resident_execution_work.write(record, work)
    entries[0]["execution_id"] = work["execution_id"]
    return resident_id, entries
