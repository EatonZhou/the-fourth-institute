from __future__ import annotations

from management_common.resource.turn_artifacts import content_part, segment_id
from management_portal.resources import get_resource_service


def display_outputs(repository, resident_id: str, execution_id: str) -> list[dict]:
    try:
        source = repository.agent_data.operation_record(segment_id(execution_id, resident_id))
    except KeyError:
        changes = get_resource_service().execution_content_changes(execution_id, actor=resident_id)
        if not changes:
            return []
        part = content_part(changes, execution_id=execution_id, actor=resident_id)
        created_at = changes[-1]["created_at"]
        repository.agent_data.put_operation_record(
            segment_id=part["segment_id"], segment_type="artifact", content=part,
            content_type="application/json", created_at=created_at,
            created_by_agent_id=resident_id, created_by_actor_ref=resident_id,
            performed_by_actor_ref=resident_id, execution_id=execution_id,
        )
    else:
        part, created_at = source["content"], source["created_at"]
    return [{"output_id": "msg_" + part["segment_id"].removeprefix("segment_"),
             "created_at": created_at, "phase": "resource_changes", "content_parts": [part]}]


def confirm_committed(repository, resident_id, execution_id, persisted):
    """Only a durable Conversation message AND durable artifact release the copy."""
    identity=segment_id(execution_id,resident_id)
    message_id="msg_"+identity.removeprefix("segment_")
    if not any(str(row.get("message_id") or "")==message_id for row in persisted):
        return
    message=repository.message(resident_id,message_id)
    if not message or str(message.get("execution_id") or "")!=execution_id:
        return
    if not any(part.get("type")=="resource_changes" and part.get("segment_id")==identity
               for part in message.get("content_parts") or []):
        return
    source=repository.agent_data.operation_record(identity)
    part=source["content"]
    if part.get("diff_truncated"):
        return
    if part.get("execution_id")!=execution_id or part.get("segment_id")!=identity:
        raise ValueError("Committed Resource card identity differs")
    get_resource_service().content_changes_committed(execution_id,resident_id,message_id,
        [row["change_id"] for row in part["changes"]])
