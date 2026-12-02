"""Optional execution usage and provenance on already-readable Chat messages.

Content, identity, permissions and reply placement belong to the required Chat
read. Failures here mark only the annotations unavailable; they cannot reject
that read or leave its caller's PostgreSQL transaction aborted.
"""
from __future__ import annotations

import copy
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from management_common.terminal_status import TERMINAL_STATUS_SQL
from management_common.location_records import located_record
from management_common.clock import utc_now_iso_millis
from management_common.portal.database import portal_database

from ..agent_data.operations import put_operation
from ..usage.normalization import merge_normalized_usage, normalize_token_usage


LOGGER = logging.getLogger(__name__)


def record_completion_details(execution_id: str, *, provider_response: Mapping | None,
                              input_variant: Mapping | None, requested_model: str = "") -> None:
    """Save the completion receipt independently of any one trace occurrence."""
    details = {}
    if provider_response:
        details["provider_response"] = dict(provider_response)
    if input_variant is not None:
        details["input_variant"] = dict(input_variant)
    if requested_model:
        details["requested_model"] = requested_model
    if not details:
        return

    def write(connection):
        execution = connection.execute(
            "SELECT agent_id FROM executions WHERE execution_id=%s FOR UPDATE", (execution_id,),
        ).fetchone()
        if execution is None:
            raise KeyError(execution_id)
        put_operation(connection, operation_id="execution_completion:" + execution_id,
                      kind="execution_completion", agent_id=execution["agent_id"],
                      created_at=utc_now_iso_millis(), data=details)

    portal_database(schema="agent").write(write)


def annotate_messages(connection: Any, messages: Sequence[dict[str, Any]]) -> None:
    by_execution: dict[str, list[dict[str, Any]]] = {}
    for message in messages:
        if message.get("execution_id"):
            by_execution.setdefault(str(message["execution_id"]), []).append(message)
    inputs = {
        (message["conversation_position"]["resident_id"], message["message_id"]): message
        for message in messages if message.get("role") == "user"
        and (message.get("conversation_position") or {}).get("resident_id")
    }
    if inputs:
        try:
            with connection.raw.transaction():
                _annotate_input_usage(connection, inputs)
        except Exception:
            LOGGER.exception("Chat input usage unavailable")
            for message in inputs.values():
                message["execution_annotations_status"] = "unavailable"
    if not by_execution:
        return
    try:
        # Chat reads can join a snapshot or a business write transaction. A
        # nested transaction gives this optional SQL a savepoint: catching a
        # database error alone would poison all subsequent statements.
        with connection.raw.transaction():
            _annotate_executions(connection, by_execution)
    except Exception:
        LOGGER.exception("Chat execution annotations unavailable")
        for related in by_execution.values():
            for message in related:
                message["execution_annotations_status"] = "unavailable"


def _annotate_executions(connection: Any, by_execution: dict[str, list[dict[str, Any]]]) -> None:
    endings = connection.execute(
        "SELECT e.execution_id,e.usage_json,e.final_message_id AS message_id,e.provider,s.backend_route_id, "
        "details.data_json AS completion_details "
        "FROM executions e LEFT JOIN provider_sessions s USING(provider_session_ref) "
        "LEFT JOIN agent_operations details ON details.operation_id='execution_completion:' || e.execution_id "
        "AND details.agent_id=e.agent_id AND details.kind='execution_completion' "
        f"WHERE e.execution_id=ANY(%s) AND e.final_message_id=ANY(%s) AND e.status IN {TERMINAL_STATUS_SQL}",
        (list(by_execution), [message["message_id"] for group in by_execution.values() for message in group]),
    ).fetchall()
    for ending in endings:
        related = [message for message in by_execution[str(ending["execution_id"])]
                   if message.get("message_id") == ending["message_id"]]
        if not related:
            continue
        try:
            raw_usage = located_record(ending["usage_json"])
            details = located_record(ending["completion_details"] or {})
            source = {
                "execution_id": str(ending["execution_id"]), "provider": str(ending["provider"]),
                "account_id": str(ending["backend_route_id"] or ""),
                **({"model": raw_usage["model"], "model_evidence": "provider_reported"} if raw_usage.get("model") else {}),
            }
            if not source.get("model") and details.get("requested_model"):
                source.update(model=details["requested_model"], model_evidence="execution_request")
            usage = {
                **normalize_token_usage(raw_usage.get("accounted") or raw_usage),
                **{key: raw_usage[key] for key in ("api_id", "model")
                   if isinstance(raw_usage.get(key), str) and raw_usage[key]},
            }
        except Exception:
            LOGGER.exception("Chat execution annotations invalid for %s", ending["execution_id"])
            for message in related:
                message["execution_annotations_status"] = "unavailable"
            continue
        for message in related:
            try:
                combined_source = {**dict(message.get("generation_source") or {}), **source}
            except Exception:
                LOGGER.exception("Chat generation source invalid for %s", message["message_id"])
                message["execution_annotations_status"] = "unavailable"
                continue
            projected_usage = dict(usage)
            variant = (message.get("usage") or {}).get("input_variant")
            if message.get("role") == "agent":
                # Historical replies carry these fields on the displayed message.
                variant = details.get("input_variant", variant)
                if "provider_response" in details:
                    message["provider_response"] = copy.deepcopy(details["provider_response"])
            if isinstance(variant, dict):
                projected_usage["input_variant"] = copy.deepcopy(variant)
            message.update(usage=projected_usage, generation_source=combined_source)


def _annotate_input_usage(connection, inputs):
    """Show the current processing chain, including attempts with no Chat output."""
    agent_ids, message_ids = zip(*inputs)
    rows = connection.execute("""
        SELECT e.agent_id, i.message_id, e.execution_id, e.status, e.usage_json,
               relation.data_json->>'predecessor_execution_id' AS predecessor
        FROM unnest(%s::text[], %s::text[]) wanted(agent_id,message_id)
        JOIN execution_inputs i ON i.message_id=wanted.message_id AND i.role='primary'
        JOIN executions e ON e.execution_id=i.execution_id AND e.agent_id=wanted.agent_id
        LEFT JOIN agent_operations relation ON relation.operation_id='execution_continuation:' || e.execution_id
            AND relation.agent_id=e.agent_id AND relation.kind='execution_continuation'
        ORDER BY e.created_at, e.execution_id
    """, (list(agent_ids), list(message_ids))).fetchall()
    attempts = {}
    for row in rows:
        attempts.setdefault((row["agent_id"], row["message_id"]), {})[row["execution_id"]] = row
    for key, by_id in attempts.items():
        predecessors = {row["predecessor"] for row in by_id.values()}
        current = next((identity for identity in reversed(by_id) if identity not in predecessors), None)
        if not current or not by_id[current]["predecessor"]:
            continue
        chain = []
        total = {}
        while current in by_id:
            row = by_id.pop(current)
            raw = located_record(row["usage_json"])
            usage = normalize_token_usage(raw.get("accounted") or raw)
            chain.append({"execution_id": current, "status": row["status"], "usage": usage})
            total = merge_normalized_usage(total, usage)
            current = row["predecessor"]
        if len(chain) > 1:
            inputs[key]["input_execution_usage"] = {"total": total, "executions": chain[::-1]}
