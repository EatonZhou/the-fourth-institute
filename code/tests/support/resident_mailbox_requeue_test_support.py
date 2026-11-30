"""Shared test fixtures for resident mailbox requeue."""

from __future__ import annotations
from datetime import datetime, timezone
import uuid
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, held_infos as resident_held_infos, execution_work as resident_execution_work, lifecycle_domain as resident_lifecycle_domain, domain_common as resident_domain_common, record_domain as resident_record_domain, input_queue_domain as resident_input_queue_domain
from management_portal.execution.agent_data.data_store import get_agent_data_store
from management_portal.execution import execution_inputs
from management_portal.society_service.resident import backend as resident_backend
from tests.support.cross_owner_storage_test_support import ACTOR


def _record(resident_id: str) -> dict:
    return resident_record_domain.find_resident(resident_id)


def _info(resident_id: str, author: str, text: str) -> str:
    """An info message waiting for the next request, as attach_to_next leaves it."""

    info_id = "msg_" + uuid.uuid4().hex
    info = resident_input_queue_domain.build_message("user", text, author, message_id=info_id)
    repository = resident_conversation_stream.get_repository()
    repository.accept_user_message(resident_id, info)
    repository.set_input_state(resident_id, info_id, "queued")
    resident_held_infos.hold(_record(resident_id), info)
    return info_id


def _round(resident_id: str, *, state: str = "cancelled", infos: tuple = (), text: str = "整理本周的测试报告", actor: str = ACTOR) -> tuple[str, list[str]]:
    """A request that ran with the infos it carried and ended in ``state``."""

    repository = resident_conversation_stream.get_repository()
    for author, info_text in infos:
        _info(resident_id, author, info_text)
    message_id = "msg_" + uuid.uuid4().hex
    request = resident_input_queue_domain.build_message("user", text, actor, message_id=message_id)
    resident_lifecycle_domain.append_conversation_message(resident_id, request)
    record = _record(resident_id)
    _, carried = resident_held_infos.attach(record, text)
    resident_held_infos.consume(record, carried, request_message_id=message_id)
    job = {
         "user_message_id": message_id, "input_message": request,
        "raw_message": text, "message": text, "actual_sent_prompt": text, "actor": actor,
        "enqueued_at": "2026-10-06T00:00:00Z", "started_at": "2026-10-06T00:00:01Z",
        "execution_id": "execution-" + uuid.uuid4().hex[:12], "execution_request": {"prompt": "x"},
        "stop_requested_at": "2026-10-06T00:00:05Z", "authorization": {"subject_ref": "old"}, "queue": [],
     "submitted_at": "2026-10-14T00:00:00Z"}
    store = get_agent_data_store()
    store.begin_execution(execution_id=job["execution_id"], agent_id=resident_id, actor_ref=actor,
                          provider=resident_backend.execution_provider(record), started_at=datetime.now(timezone.utc).isoformat())
    execution_inputs.attach(store, job["execution_id"], [{"message_id": message_id, "role": "primary", "accepted_at": resident_domain_common.now_iso()}])
    resident_execution_work.retain_input_checkpoint(record, job, carried)
    repository.set_input_state(resident_id, message_id, "running")
    if state != "running":
        store.finish_execution(job["execution_id"], status=state, finished_at=resident_domain_common.now_iso())
        repository.set_input_state(resident_id, message_id, state, error={"message": "provider error"} if state == "failed" else None)
    if state == "cancelled":
        notice = resident_input_queue_domain.resident_execution_stopped_event(actor, job)
        resident_lifecycle_domain.append_conversation_message(resident_id, notice)
    return message_id, [item["message_id"] for item in carried]
