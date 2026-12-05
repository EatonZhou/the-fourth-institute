"""Off-trace artifacts and notices. Only immutable, identical turn diffs are shared."""
from __future__ import annotations

from management_common.json_columns import json_text, json_value
from management_common.location_records import located_record

# The optional string fields of historical segment-shaped operation records.
# Keep absent fields absent, and preserve irregular/unknown fields in extra.
TEXT_FIELDS = ("segment_type", "content_type", "execution_id", "created_by_actor_ref",
               "performed_by_actor_ref", "started_at", "finished_at", "status")
_KEYS = ", ".join(repr(field) for field in TEXT_FIELDS)
_TEXT_OBJECT = ", ".join(f"'{field}', a.{field}" for field in TEXT_FIELDS)

TABLE_SQL = f"""
CREATE TABLE agent_artifacts (
    operation_id text PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN ('artifact','notice')),
    agent_id text NOT NULL,
    session_ref text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL,
    {', '.join(field + ' text' for field in TEXT_FIELDS)},
    has_segment_id boolean NOT NULL DEFAULT false,
    has_agent_id boolean NOT NULL DEFAULT false,
    created_at_text text,
    content jsonb COMPRESSION lz4,
    metadata jsonb COMPRESSION lz4,
    extra jsonb COMPRESSION lz4 NOT NULL DEFAULT '{{}}',
    chat_display jsonb COMPRESSION lz4,
    native_turn_id text REFERENCES agent_artifacts(operation_id),
    native_part_index integer,
    CHECK ((native_turn_id IS NULL) = (native_part_index IS NULL)),
    CHECK (native_part_index IS NULL OR (kind='notice' AND native_part_index>=0))
);
CREATE INDEX agent_artifacts_agent_time_idx ON agent_artifacts(agent_id,created_at DESC,operation_id DESC)
    WHERE kind='artifact';
CREATE INDEX agent_artifacts_notice_message_idx ON agent_artifacts ((metadata#>>'{{message,message_id}}'))
    WHERE kind='notice';
CREATE VIEW agent_artifact_records AS
SELECT a.operation_id,a.kind,a.agent_id,a.session_ref,a.created_at,
       restored.metadata, a.content, a.execution_id,
       a.extra || jsonb_strip_nulls(jsonb_build_object({_TEXT_OBJECT},
            'created_at',a.created_at_text,'segment_id',CASE WHEN a.has_segment_id THEN a.operation_id END,
            'created_by_agent_id',CASE WHEN a.has_agent_id THEN a.agent_id END))
         || CASE WHEN a.content IS NULL THEN '{{}}' ELSE jsonb_build_object('content',a.content) END
         || CASE WHEN restored.metadata IS NULL THEN '{{}}' ELSE jsonb_build_object('metadata',restored.metadata) END
       AS data_json
FROM agent_artifacts a LEFT JOIN agent_artifacts native ON native.operation_id=a.native_turn_id
CROSS JOIN LATERAL (SELECT CASE WHEN a.native_turn_id IS NULL THEN a.metadata
    ELSE jsonb_set(a.metadata,ARRAY['message','parts',a.native_part_index::text,'diff'],native.content->'diff') END
    AS metadata) restored;
"""

# A notice may share one immutable file diff. Everything else in the part,
# including its position, remains the notice's own record.
_TURN_DIFF = """
    SELECT source.operation_id AS source_id,(p.ord-1)::integer AS idx
    FROM jsonb_array_elements(CASE WHEN jsonb_typeof(src.data_json#>'{metadata,message,parts}')='array'
        THEN src.data_json#>'{metadata,message,parts}' ELSE '[]' END) WITH ORDINALITY p(part,ord)
    JOIN agent_artifacts source ON source.operation_id=p.part->>'segment_id'
    WHERE src.data_json#>>'{metadata,kind}'='assistant_message'
      AND source.kind='artifact' AND source.agent_id=src.agent_id
      AND source.execution_id<>'' AND source.execution_id=src.data_json->>'execution_id'
      AND source.operation_id=source.content->>'segment_id'
      AND source.content->>'type'='native_turn' AND p.part->>'type'='native_turn'
      AND jsonb_typeof(p.part->'diff')='string' AND jsonb_typeof(source.content->'diff')='string'
      AND convert_to(p.part->>'diff','UTF8')=convert_to(source.content->>'diff','UTF8')
    ORDER BY p.ord LIMIT 1
"""


def insert_records(source_sql: str, *, notices: bool) -> str:
    """Split the original envelope, removing an identical diff before it reaches TOAST."""
    fields = ", ".join(TEXT_FIELDS)
    extracted = ", ".join(
        f"CASE WHEN jsonb_typeof(data_json->'{key}')='string' THEN data_json->>'{key}' END"
        for key in TEXT_FIELDS
    )
    metadata = "data_json->'metadata'"
    join = ""
    reference = "NULL,NULL"
    if notices:
        join = f"LEFT JOIN LATERAL ({_TURN_DIFF}) native ON TRUE"
        metadata = (f"CASE WHEN native.idx IS NULL THEN {metadata} ELSE ({metadata}) "
                    "#- ARRAY['message','parts',native.idx::text,'diff'] END")
        reference = "native.source_id,native.idx"
    return f"""INSERT INTO agent_artifacts(operation_id,kind,agent_id,session_ref,created_at,
            {fields},has_segment_id,has_agent_id,created_at_text,content,metadata,native_turn_id,native_part_index,extra)
        SELECT operation_id,kind,agent_id,session_ref,created_at,{extracted},
            COALESCE(data_json->'segment_id'=to_jsonb(operation_id),false),
            COALESCE(data_json->'created_by_agent_id'=to_jsonb(agent_id),false),
            CASE WHEN jsonb_typeof(data_json->'created_at')='string' THEN data_json->>'created_at' END,
            data_json->'content',{metadata},{reference},
            (data_json - 'content' - 'metadata') - ARRAY(
                SELECT k FROM unnest(ARRAY[{_KEYS},'created_at']) k WHERE jsonb_typeof(data_json->k)='string'
                UNION ALL SELECT 'segment_id' WHERE data_json->'segment_id'=to_jsonb(operation_id)
                UNION ALL SELECT 'created_by_agent_id' WHERE data_json->'created_by_agent_id'=to_jsonb(agent_id))
        FROM ({source_sql}) src {join}"""


def put_artifact(connection, *, operation_id, kind, agent_id, created_at, data, session_ref=""):
    encoded = json_text(data)
    source = """SELECT %s::text AS operation_id,%s::text AS kind,%s::text AS agent_id,
        %s::text AS session_ref,%s::timestamptz AS created_at,%s::jsonb AS data_json"""
    added = connection.execute(insert_records(source, notices=kind == "notice") + " ON CONFLICT DO NOTHING RETURNING operation_id",
                               (operation_id, kind, agent_id, session_ref, created_at, encoded)).fetchone()
    if not added:
        existing = connection.execute(
            """SELECT data_json FROM agent_artifact_records WHERE operation_id=%s
               AND kind=%s AND agent_id=%s AND session_ref=%s""",
            (operation_id, kind, agent_id, session_ref),
        ).fetchone()
        if existing is None or located_record(existing["data_json"]) != json_value(encoded):
            raise ValueError("Operation identity refers to different facts")
    return operation_id
