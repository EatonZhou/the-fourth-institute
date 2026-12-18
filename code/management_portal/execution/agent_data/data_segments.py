"""Segments: immutable captured content, its payloads and the relations between Segments."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping, Sequence
from copy import deepcopy
from typing import Any

from management_common.database.time import instant, iso_time
from management_common.json_columns import json_value
from management_common.location_records import located_record

from management_common.canonical_json import canonical_json
from .compaction_payloads import snapshot_parts, write_parts
from .record_values import in_batches, json_document, new_identifier, utc_now


SEGMENT_TYPES = frozenset({
    "input",
    "model",
    "tool",
    "compaction",
    "harness",
})
RELATION_TYPES = frozenset({
    "derived_from",
    "transformed_from",
    "extracted_from",
    "merged_from",
})


def _content_bytes(content: object, content_type: str) -> bytes:
    if isinstance(content, bytes):
        return content
    if content_type == "application/json" or not isinstance(content, str):
        return canonical_json(content).encode("utf-8")
    return content.encode("utf-8")


def _decode_content(raw: bytes, content_type: str) -> Any:
    text = raw.decode("utf-8", errors="replace")
    if content_type == "application/json":
        return json.loads(text)
    return text


class SegmentIdentityConflict(ValueError):
    def __init__(self, segment_id: str) -> None:
        self.segment_id = segment_id
        super().__init__(f"Segment identity refers to different immutable content: {segment_id}")


def _payload(connection: Any, raw: bytes, content_type: str, created_at: str, ref: str, *, snapshot: bool) -> Any:
    parts = snapshot_parts(raw) if snapshot else None
    row = connection.execute(
        """INSERT INTO payloads(payload_ref, byte_length, content_type, body, created_at)
           VALUES (%s,%s,%s,%s,%s) ON CONFLICT(payload_ref) DO NOTHING
           RETURNING payload_key, content_type""", (ref, len(raw), content_type, None if parts else raw, created_at),
    ).fetchone()
    if row is not None and parts:
        write_parts(connection, row["payload_key"], parts)
    if row is None:
        row = connection.execute(
            "SELECT payload_key, content_type FROM payloads WHERE payload_ref=%s", (ref,),
        ).fetchone()
    return row


def _segment_record(row: Any, content: Any) -> dict[str, Any]:
    return {
        "segment_id": str(row["segment_id"]),
        "segment_type": str(row["segment_type"]),
        "started_at": (iso_time(row["started_at"]) or ""),
        "finished_at": (iso_time(row["finished_at"]) or ""),
        "status": str(row["status"]),
        "created_by_actor_ref": str(row["created_by_actor_ref"]),
        "performed_by_actor_ref": str(row["performed_by_actor_ref"]),
        "content": content,
        "content_ref": str(row["content_ref"]),
        "content_sha256": str(row["content_ref"]).removeprefix("payload_"),
        "content_type": str(row["content_type"]),
        "metadata": located_record(row["metadata_json"] or {}),
        "created_by_agent_id": str(row["created_by_agent_id"]),
        "execution_id": str(row["execution_id"]),
    }


def insert_segment(
    connection: Any,
    *,
    segment_id: str,
    segment_type: str,
    content: object,
    started_at: str,
    finished_at: str,
    status: str,
    created_by_actor_ref: str,
    performed_by_actor_ref: str,
    content_type: str,
    metadata: Mapping[str, Any],
    created_by_agent_id: str,
    execution_id: str,
    compressed_source_ids: Sequence[str] | None = None,
    replay_model_item: bool = False,
    replay_tool_item: bool = False,
) -> str:
    if segment_type not in SEGMENT_TYPES:
        raise ValueError(f"invalid Segment type: {segment_type}")
    clean_id = str(segment_id or "").strip()
    if not clean_id:
        raise ValueError("Segment identity is required")
    at = str(finished_at or started_at or utc_now())
    clean_content_type = str(content_type or "text/plain; charset=utf-8")
    raw = _content_bytes(content, clean_content_type)
    payload_ref = "payload_" + hashlib.sha256(raw).hexdigest()
    forbidden = {"hidden_from_chat", "show_in_chat", "send_to_ai", "native_id"}
    if forbidden.intersection(metadata):
        raise ValueError("Segment metadata cannot store consumer eligibility or transport aliases")
    metadata_json = json_document(dict(metadata))
    if compressed_source_ids is not None and segment_type != "compaction":
        raise ValueError("Only compactions have compressed sources")
    if replay_model_item or replay_tool_item or compressed_source_ids is not None:
        # A second observer may see the same item while the first is committing.
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (clean_id,))
    existing = connection.execute(
        '''SELECT s.segment_type,s.metadata_json,s.created_by_agent_id,s.execution_id,p.payload_ref AS content_ref, coalesce(s.type_override,p.content_type) AS content_type
           FROM segments s JOIN payloads p USING(payload_key) WHERE segment_id=%s''', (clean_id,)
    ).fetchone()
    if existing is not None:
        if replay_model_item:
            if (existing["segment_type"] != segment_type or existing["content_ref"] != payload_ref
                    or existing["created_by_agent_id"] != created_by_agent_id or existing["execution_id"] != execution_id):
                raise SegmentIdentityConflict(clean_id)
            return clean_id
        recorded = located_record(existing["metadata_json"])
        incoming = json_value(metadata_json)
        if replay_tool_item:
            if (segment_type != "tool" or existing["execution_id"] != execution_id
                    or existing["created_by_agent_id"] != created_by_agent_id):
                raise SegmentIdentityConflict(clean_id)
            # Preserve the first native observation, including its absence.
            # Compare every other fact and the digest without reading the body.
            recorded.pop("provider_observation", None)
            incoming.pop("provider_observation", None)
        content_identity = (
            str(existing["segment_type"]),
            str(existing["content_ref"]),
            str(existing["content_type"]),
            recorded,
        )
        if content_identity != (
            segment_type,
            payload_ref,
            clean_content_type,
            incoming,
        ):
            raise SegmentIdentityConflict(clean_id)
        return clean_id
    source_keys = None
    if compressed_source_ids is not None:
        ids = sorted(set(compressed_source_ids))
        source_keys = [row["segment_key"] for row in connection.execute(
            "SELECT segment_key FROM segments WHERE segment_id=ANY(%s) ORDER BY segment_id FOR KEY SHARE",
            (ids,),
        )]
        if len(ids) != len(source_keys):
            raise ValueError("Unknown compaction source Segment")
    # The payload is written only once its Segment row is certain to follow,
    # so a rejected or conflicting Segment leaves no unreferenced payload.
    payload = _payload(connection, raw, clean_content_type, at, payload_ref,
                       snapshot=segment_type == "compaction" and clean_content_type == "application/json")
    connection.execute(
        """INSERT INTO segments(segment_id, segment_type, started_at, finished_at, status,
                    created_by_actor_ref, performed_by_actor_ref, payload_key, type_override,
                    metadata_json, created_by_agent_id, execution_id, compressed_source_keys)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (clean_id, segment_type, instant(str(started_at or "")), instant(str(finished_at or "")),
         str(status or "completed"), str(created_by_actor_ref or ""), str(performed_by_actor_ref or ""),
         payload["payload_key"], clean_content_type if clean_content_type != payload["content_type"] else None,
         metadata_json, str(created_by_agent_id or ""), str(execution_id or ""), source_keys),
    )
    return clean_id


# Context and Chat reads omit the source list, which is needed only for
# ancestry evidence. Reading segment.* would detoast it for every snapshot.
_SEGMENT_FIELDS = """
    segment.segment_type, segment.started_at, segment.finished_at, segment.status,
    segment.created_by_actor_ref, segment.performed_by_actor_ref,
    payload.payload_ref AS content_ref, segment.metadata_json,
    segment.created_by_agent_id, segment.execution_id,
"""
_WITH_PAYLOAD = """
    SELECT segment.segment_id, {fields} payload.payload_key,
           coalesce(segment.type_override,payload.content_type) AS content_type,
           payload.body AS payload_body
    FROM segments AS segment JOIN payloads_read AS payload USING(payload_key)
"""


def read_segment(
    connection: Any,
    segment_id: str,
) -> dict[str, Any]:
    row = connection.execute(
        _WITH_PAYLOAD.format(fields=_SEGMENT_FIELDS) + " WHERE segment.segment_id = %s",
        (segment_id,),
    ).fetchone()
    if row is None:
        raise KeyError(segment_id)
    raw = bytes(row["payload_body"])
    return _segment_record(
        row, _decode_content(raw, str(row["content_type"]))
    )


def _payload_rows(
    connection: Any, requested: Sequence[str], *, fields: str = "",
) -> Iterator[tuple[Any, Any]]:
    # Distinct occurrences can share bytes but interpret them differently.
    # Keep mutable JSON independent even when two occurrences share a decode.
    decoded = {}
    query = _WITH_PAYLOAD.format(fields=fields) + " WHERE segment.segment_id = ANY(%s)"
    for chunk in in_batches(requested):
        for row in connection.execute(query, (chunk,)):
            key = (row["payload_key"], row["content_type"])
            if key in decoded:
                content = deepcopy(decoded[key])
            else:
                content = decoded[key] = _decode_content(bytes(row["payload_body"]), row["content_type"])
            yield row, content


def read_segment_contents(connection: Any, segment_ids: Sequence[str]) -> dict[str, Any]:
    """Only bodies for Chat rows that already carry their own message metadata."""
    return {row["segment_id"]: content
            for row, content in _payload_rows(connection, list(dict.fromkeys(segment_ids)))}


def read_segments(
    connection: Any,
    segment_ids: Sequence[str],
    *, allow_missing: bool = False,
) -> list[dict[str, Any]]:
    requested = list(dict.fromkeys(
        str(item or "").strip()
        for item in segment_ids
        if str(item or "").strip()
    ))
    found = {row["segment_id"]: _segment_record(row, content)
             for row, content in _payload_rows(connection, requested, fields=_SEGMENT_FIELDS)}
    missing = next((item for item in requested if item not in found), "")
    if missing and not allow_missing:
        raise KeyError(missing)
    return [found[item] for item in requested if item in found]


def interactive_tool_facts_in(connection, segment_ids, execution_ids):
    """Chat and settlement pass alternating call and result IDs, including missing slots.

    apply_tool_statuses checks the call's author and reads answers from the result.
    Keep both facts in one query without transferring the original questions.
    """
    result_ids = list(dict.fromkeys(sid for sid in segment_ids[1::2] if sid))
    segments = {}
    for chunk in in_batches(list(dict.fromkeys(sid for sid in segment_ids if sid))):
        for row in connection.execute("""
            SELECT s.segment_id, s.created_by_agent_id, coalesce(s.type_override,p.content_type) AS content_type,
                   CASE WHEN s.segment_id=ANY(%s) THEN p.body END AS body
            FROM segments s JOIN payloads_read p USING(payload_key) WHERE s.segment_id=ANY(%s)
        """, (result_ids, chunk)):
            facts = {"created_by_agent_id": row["created_by_agent_id"]}
            if row["body"] is not None:
                facts["content"] = _decode_content(bytes(row["body"]), row["content_type"])
            segments[row["segment_id"]] = facts
    executions = connection.execute("""SELECT execution_id,status,provider_turn_id FROM executions
        WHERE execution_id=ANY(%s)""", (list(execution_ids),)).fetchall() if execution_ids else []
    return segments, {row["execution_id"]: dict(row) for row in executions}


def existing_segment_ids(
    connection: Any,
    segment_ids: Sequence[str],
) -> set[str]:
    found: set[str] = set()
    for chunk in in_batches(segment_ids):
        placeholders = ",".join("%s" for _ in chunk)
        found.update(
            str(row["segment_id"])
            for row in connection.execute(
                f"SELECT segment_id FROM segments "
                f"WHERE segment_id IN ({placeholders})",
                chunk,
            ).fetchall()
        )
    return found


def read_segment_members(connection: Any, ids: list[str]) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for chunk in in_batches(ids):
        placeholders = ",".join("%s" for _ in chunk)
        for row in connection.execute(
            f"SELECT segment_id, segment_type, started_at, finished_at, metadata_json, execution_id "
            f"FROM segments WHERE segment_id IN ({placeholders})",
            chunk,
        ).fetchall():
            found[str(row["segment_id"])] = {
                "segment_id": str(row["segment_id"]),
                "segment_type": str(row["segment_type"]),
                "started_at": (iso_time(row["started_at"]) or ""),
                "finished_at": (iso_time(row["finished_at"]) or ""),
                "metadata": located_record(row["metadata_json"] or {}),
                "execution_id": str(row["execution_id"] or ""),
            }
    return [found[item] for item in ids if item in found]


class SegmentRecords:
    """Writes and reads of Segments, each in its own transaction."""

    def __init__(self, database: Any) -> None:
        self.database = database

    def put_segment(
        self,
        *,
        segment_id: str = "",
        segment_type: str,
        content: object,
        started_at: str = "",
        finished_at: str = "",
        status: str = "completed",
        created_by_actor_ref: str = "",
        performed_by_actor_ref: str = "",
        content_type: str = "text/plain; charset=utf-8",
        metadata: Mapping[str, Any] | None = None,
        created_by_agent_id: str = "",
        execution_id: str = "",
        compressed_source_ids: Sequence[str] | None = None,
        replay_model_item: bool = False,
        replay_tool_item: bool = False,
    ) -> str:
        resolved_id = str(segment_id or new_identifier("segment"))
        return self.database.write(
            lambda connection: insert_segment(
                connection,
                segment_id=resolved_id,
                segment_type=segment_type,
                content=content,
                started_at=started_at,
                finished_at=finished_at,
                status=status,
                created_by_actor_ref=created_by_actor_ref,
                performed_by_actor_ref=performed_by_actor_ref,
                content_type=content_type,
                metadata=metadata or {},
                created_by_agent_id=created_by_agent_id,
                execution_id=execution_id,
                compressed_source_ids=compressed_source_ids, replay_model_item=replay_model_item,
                replay_tool_item=replay_tool_item,
            )
        )

    def has_segment(self, segment_id: str) -> bool:
        """Whether an identity names captured content, rather than an operation."""
        with self.database.read() as connection:
            return bool(connection.execute(
                "SELECT 1 FROM segments WHERE segment_id=%s", (segment_id,),
            ).fetchone())

    def segment(self, segment_id: str) -> dict[str, Any]:
        with self.database.read() as connection:
            return read_segment(connection, str(segment_id or ""))

    def add_relations(
        self,
        relations: Sequence[Mapping[str, Any]],
    ) -> None:
        normalized: list[dict[str, Any]] = []
        for relation in relations:
            relation_type = str(relation.get("relation_type") or "")
            if relation_type not in RELATION_TYPES:
                raise ValueError(f"invalid Segment relation: {relation_type}")
            source = str(relation.get("source_segment_id") or "")
            target = str(relation.get("target_segment_id") or "")
            operation_id = str(relation.get("operation_id") or "")
            if not source or not target:
                raise ValueError("Segment relation endpoints are required")
            normalized.append({
                "relation_type": relation_type,
                "source_segment_id": source,
                "target_segment_id": target,
                "operation_id": operation_id,
                "operation_type": str(relation.get("operation_type") or ""),
                "operation_version": str(relation.get("operation_version") or ""),
                "created_at": str(relation.get("created_at") or utc_now()),
                "actor_ref": str(relation.get("actor_ref") or ""),
                "metadata_json": json_document(dict(relation.get("metadata") or {})),
            })

        def write(connection: Any) -> None:
            connection.executemany(
                '\n                INSERT INTO segment_relations(\n                    relation_type, source_segment_key,\n                    target_segment_key, operation_id, operation_type,\n                    operation_version, created_at, actor_ref, metadata_json\n                ) VALUES (%s, segment_key_of(%s), segment_key_of(%s), %s, %s, %s, %s, %s, %s)\n                ON CONFLICT DO NOTHING\n                ',
                [tuple(item[key] for key in (
                    "relation_type", "source_segment_id",
                    "target_segment_id", "operation_id", "operation_type",
                    "operation_version", "created_at", "actor_ref", "metadata_json",
                )) for item in normalized],
            )

        if normalized:
            self.database.write(write)

    def segment_members(self, segment_ids: Sequence[str]) -> list[dict[str, Any]]:
        """Segments in the given order, without their content bodies."""

        with self.database.read() as connection:
            return read_segment_members(connection, [str(item) for item in segment_ids])
