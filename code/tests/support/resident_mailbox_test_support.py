"""Shared test fixtures for resident mailbox."""

from __future__ import annotations
import uuid
from datetime import datetime, timedelta, timezone
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, execution_work as resident_execution_work, lifecycle_domain as resident_lifecycle_domain, record_domain as resident_record_domain, input_queue_domain as resident_input_queue_domain
from tests.support.cross_owner_storage_test_support import ACTOR


def _queue(team, count: int = 4, *, actors: list[str] | None = None, business_refs=None) -> tuple[str, list[str]]:
    resident_id = team.target["resident_id"]
    entries = []
    for index in range(count):
        message_id = "msg_" + uuid.uuid4().hex
        actor = (actors or [])[index] if actors else ACTOR
        user_item = resident_input_queue_domain.build_message("user", f"第 {index} 条：{message_id}", actor, message_id=message_id)
        if business_refs and index in business_refs:
            user_item["business_ref"] = business_refs[index]
        # The head runs, so it is in the trace; the others wait in the Mailbox.
        if index == 0:
            resident_lifecycle_domain.append_conversation_message(resident_id, user_item)
        else:
            resident_lifecycle_domain.accept_resident_user_message(resident_id, user_item)
        resident_conversation_stream.get_repository().set_input_state(resident_id, message_id, "queued")
        entries.append({
            **({"execution_id": f"mailbox-execution-{index}"} if index == 0 else {}), "user_message_id": message_id, "input_message": user_item,
            "message": f"第 {index} 条", "actor": actor,
            "enqueued_at": (datetime(2026, 10, 3, tzinfo=timezone.utc) + timedelta(minutes=index)).isoformat(),
        })
    record = resident_record_domain.find_resident(resident_id)
    resident_execution_work.write(record, {**entries[0], "queue": entries[1:]})
    return resident_id, [item["user_message_id"] for item in entries]


def _waiting(resident_id: str) -> list[dict]:
    return resident_execution_work.read(resident_record_domain.find_resident(resident_id)).get("queue", [])
