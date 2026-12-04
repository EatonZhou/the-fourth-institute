"""Offline Society input migration. Default is a repeatable-read, read-only inventory."""
import argparse
from collections import Counter
import json
import os

import psycopg
from psycopg.rows import dict_row


# Bind both ends to the same Resident and use the recorded input order.
# The current Mailbox overrides historical membership (including a split).
GROUPS = """
WITH history AS (
 SELECT DISTINCT ON (g.resident_id,m.message_id)
   g.resident_id,m.message_id,g.message_id AS group_id,(pos-1)::integer AS position,
   g.error_json->>'code' AS reason
 FROM agent.segment_relations r
 JOIN agent.segments src ON src.segment_key=r.source_segment_key
 JOIN agent.segments dst ON dst.segment_key=r.target_segment_key
 JOIN society.conversation_input_states g
 ON g.resident_id=dst.created_by_agent_id AND g.message_id=dst.metadata_json#>>'{message,message_id}'
 JOIN society.conversation_input_states m
 ON m.resident_id=g.resident_id AND m.message_id=src.metadata_json#>>'{message,message_id}'
 CROSS JOIN LATERAL jsonb_array_elements(dst.metadata_json#>'{message,parts}') part
 CROSS JOIN LATERAL jsonb_array_elements(part->'members') WITH ORDINALITY member(item,pos)
 WHERE r.operation_type='message.group' AND src.created_by_agent_id=g.resident_id
 AND part->>'type'='mailbox' AND member.item->>'message_id'=m.message_id
 ORDER BY g.resident_id,m.message_id,r.created_at DESC,r.target_segment_key DESC
), ownership AS (
 SELECT resident_id,message_id,group_id,position FROM history h
 WHERE reason IS DISTINCT FROM 'mailbox_split'
 AND NOT EXISTS (SELECT FROM society.resident_mailbox b WHERE (b.resident_id,b.message_id)=(h.resident_id,h.message_id))
 UNION ALL
 SELECT resident_id,message_id,group_id,position FROM society.resident_mailbox WHERE group_id<>''
)
SELECT o.*,g.state AS outcome,g.updated_at AS finished_at,
 (m.state='queued' AND g.state IN ('completed','failed','cancelled')
 AND g.error_json->>'code' IS DISTINCT FROM 'mailbox_split'
 AND NOT EXISTS(SELECT FROM society.resident_mailbox b WHERE (b.resident_id,b.message_id)=(m.resident_id,m.message_id))
 AND NOT EXISTS(SELECT FROM society.resident_execution_work w WHERE w.resident_id=m.resident_id
 AND w.input_message_id=m.message_id)
 AND NOT EXISTS(SELECT FROM agent.execution_inputs i JOIN agent.executions e USING(execution_id)
 WHERE e.agent_id=m.resident_id AND i.message_id=m.message_id AND
 (e.created_at>g.updated_at OR (i.role='primary' AND e.created_at>=m.updated_at)))) AS settle,
 (to_jsonb(m)->>'group_id', (to_jsonb(m)->>'group_position')::integer)
 IS DISTINCT FROM (o.group_id,o.position) AS bind
FROM ownership o JOIN society.conversation_input_states m USING(resident_id,message_id)
JOIN society.conversation_input_states g ON g.message_id=o.group_id AND g.resident_id=o.resident_id
"""
RUNNING = """
SELECT m.resident_id,m.message_id,e.execution_id,e.status AS outcome,e.finished_at,e.final_message_id
FROM society.conversation_input_states m CROSS JOIN LATERAL (
 SELECT e.* FROM agent.execution_inputs i JOIN agent.executions e USING(execution_id)
 WHERE i.message_id=m.message_id AND e.agent_id=m.resident_id
 ORDER BY e.created_at DESC,e.execution_id DESC LIMIT 1) e
WHERE m.state='running' AND e.status IN ('completed','failed','cancelled') AND e.finished_at>=m.updated_at
AND NOT EXISTS(SELECT FROM society.resident_execution_work w WHERE w.resident_id=m.resident_id AND w.input_message_id=m.message_id)
AND NOT EXISTS(SELECT FROM society.resident_mailbox b WHERE (b.resident_id,b.message_id)=(m.resident_id,m.message_id))
"""


def install_group_schema(db):
    db.execute("ALTER TABLE society.conversation_input_states ADD COLUMN IF NOT EXISTS group_id text,"
               "ADD COLUMN IF NOT EXISTS group_position integer")
    db.execute("CREATE INDEX IF NOT EXISTS conversation_input_states_group_idx ON "
               "society.conversation_input_states(resident_id,group_id,group_position) WHERE group_id IS NOT NULL")
    db.execute("ALTER TABLE IF EXISTS society.resident_delivery_work ADD COLUMN IF NOT EXISTS terminal_pending boolean NOT NULL DEFAULT false")


def bind_groups(cur, groups):
    cur.executemany("UPDATE society.conversation_input_states SET group_id=%(group_id)s,group_position=%(position)s "
                    "WHERE resident_id=%(resident_id)s AND message_id=%(message_id)s", [g for g in groups if g['bind']])


def migrate(db, apply, reviewed):
    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ" + ("" if apply else " READ ONLY"))
    db.execute("SET LOCAL lock_timeout='5s'")
    if apply:
        install_group_schema(db)
    groups = list(db.execute(GROUPS))
    running = list(db.execute(RUNNING))
    if apply:
        approved = {(x['resident_id'], x['message_id'], x['execution_id'], x['final_message_id']) for x in reviewed}
        for row in running:
            if row['outcome']=='completed' and tuple(row[k] for k in ('resident_id','message_id','execution_id','final_message_id')) not in approved:
                raise ValueError(f"Review output wiring for {row['execution_id']} before settling")
        with db.cursor() as cur:
            bind_groups(cur, groups)
            cur.executemany("UPDATE society.conversation_input_states SET state=%(outcome)s,updated_at=%(finished_at)s,"
                            "error_json=CASE WHEN %(outcome)s::text='completed' THEN '{}'::jsonb ELSE "
                            "jsonb_build_object('grouped_into_message_id',%(group_id)s::text) END "
                            "WHERE resident_id=%(resident_id)s AND message_id=%(message_id)s AND state='queued'",
                            [g for g in groups if g['settle']])
            cur.executemany("UPDATE society.conversation_input_states SET state=%(outcome)s,updated_at=%(finished_at)s "
                            "WHERE resident_id=%(resident_id)s AND message_id=%(message_id)s AND state='running'",running)
    return {"apply":apply,"bind":sum(g['bind'] for g in groups),"settle_groups":dict(Counter(g['outcome'] for g in groups if g['settle'])),
            "running":running}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--reviewed-replies',type=argparse.FileType('r'))
    args = parser.parse_args()
    with psycopg.connect(os.environ['PORTAL_DATABASE_URL'],row_factory=dict_row) as db:
        result = migrate(db,args.apply,json.load(args.reviewed_replies) if args.reviewed_replies else [])
    print(json.dumps(result,indent=2,default=str))
