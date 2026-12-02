"""Terminal facts a SocietyService stop dropped before a Resident's reply was routed.

The coordinator holds terminal facts in memory between the Conversation commit
and their consumption, so a stop in that gap loses them: the reply of a
Resident with Output route wires never starts its Trigger Path, and a Family
request stays at "Router 正在选择成员" (10-29: a publish restart came 2 s after
the Router finished). Once after each start, completed turns that a previous
process finalized but never routed are queued again as completed facts.
Consuming a fact twice delivers its Output once. Unfinished Family routing
requests additionally retain eligibility beyond the process-start lookback;
their persisted dispatch intent identifies the exact Router input.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from management_common.database.time import instant, iso_time
from management_portal.execution import transaction_facts

# A dropped fact is seconds older than the stop that dropped it; the margin
# also covers a consumption retry that was still waiting when it stopped.
# An unresolved Family route is selected by its durable request instead.
LOOKBACK = timedelta(minutes=30)


def _candidates_sql() -> str:
    from .family.task_receipts import RECEIPTS

    return f"""
SELECT e.agent_id, e.execution_id, e.actor_ref, x.message_id
  FROM {transaction_facts.execution_facts()} e
  JOIN {transaction_facts.input_facts()} x ON x.execution_id = e.execution_id AND x.role = 'primary'
 WHERE e.status = 'completed' AND COALESCE(e.final_message_id, '') <> ''
   AND e.finished_at < %s
   AND (e.finished_at >= %s OR EXISTS (
       -- An unfinished Family request owns its Router's recovery regardless
       -- of age. Completed/cancelled requests must not be resurrected.
       SELECT 1 FROM ({RECEIPTS}) task
       JOIN conversation_input_states parent
         ON parent.resident_id=task.facade_id
        AND parent.message_id=task.source_message_id
        AND parent.state='queued'
       WHERE task.message_id=x.message_id
         AND task.target_id=e.agent_id
         AND task.trigger='route'))
   AND EXISTS (SELECT 1 FROM lineage_edges w JOIN lineages l ON l.lineage_id = w.lineage_id
                WHERE w.source_node_id = e.agent_id AND w.edge_type = 'route'
                  AND w.deleted_at IS NULL AND l.deleted_at IS NULL)
   -- A crash between opening the output path and dispatching its packets
   -- leaves only the pending root. Resume that same occurrence on startup.
   AND NOT EXISTS (SELECT 1 FROM trigger_paths p
                    WHERE p.root_node_id=e.agent_id
                      AND (p.input_json -> 'payload') @> jsonb_build_object('execution_id', e.execution_id)
                      AND (p.status <> 'active' OR EXISTS (
                          SELECT 1 FROM trigger_path_steps s WHERE s.trigger_path_id=p.trigger_path_id
                            AND (s.kind <> 'event' OR s.node_id <> p.root_node_id OR s.status <> 'pending'))))
   -- A requeued input belongs to its newer attempt, including a failed or
   -- still-running attempt. Do not route a previous answer in its place.
   AND NOT EXISTS (SELECT 1 FROM {transaction_facts.execution_facts()} newer
                    JOIN {transaction_facts.input_facts()} nx USING(execution_id)
                    WHERE newer.agent_id=e.agent_id AND nx.message_id=x.message_id
                      AND (newer.created_at,newer.execution_id)>(e.created_at,e.execution_id)
                      AND newer.execution_id NOT IN (
                          WITH RECURSIVE ancestry AS (
                              SELECT c.predecessor_execution_id FROM {transaction_facts.continuation_facts()} c
                               WHERE c.operation_id='execution_continuation:' || e.execution_id
                              UNION
                              SELECT c.predecessor_execution_id FROM {transaction_facts.continuation_facts()} c
                               JOIN ancestry a ON c.operation_id='execution_continuation:' || a.predecessor_execution_id
                          ) SELECT predecessor_execution_id FROM ancestry))
   -- An open Program handoff is settled by handoff recovery instead.
   AND NOT EXISTS (SELECT 1 FROM trigger_path_steps s
                    WHERE s.kind = 'resident' AND s.node_id = e.agent_id AND s.input_message_id = x.message_id
                      AND s.status IN ('pending', 'running', 'waiting')
                      AND NOT EXISTS (SELECT 1 FROM trigger_path_execution_links link
                                      WHERE link.step_id=s.step_id AND link.execution_id=e.execution_id))
 ORDER BY e.finished_at, e.execution_id"""


def _repository():
    from .resident.conversation_stream import get_repository

    return get_repository()


def find(started_at: str, *, lookback: timedelta = LOOKBACK) -> list[dict[str, Any]]:
    """Recover recent outputs and unresolved Family routes before ``started_at``."""
    from .runtime.contracts import ResidentTerminalFact
    from .state_store import get_lineage_data_store
    cutoff = instant(started_at)
    if cutoff is None:
        return []
    with get_lineage_data_store().database.read() as connection:
        rows = connection.execute(_candidates_sql(), (cutoff, cutoff - lookback)).fetchall()
    repository = _repository()
    facts: list[dict[str, Any]] = []
    for row in rows:
        resident_id, message_id = str(row["agent_id"]), str(row["message_id"])
        try:
            state = repository.input_state(resident_id, message_id)
            # Only the stopped process finalized this input. A turn this
            # process finalizes reports its own fact.
            finished = instant(state.get("updated_at"))
            if str(state.get("state") or "") != "completed" or finished is None or finished >= cutoff:
                continue
            facts.append(ResidentTerminalFact(
                resident_id=resident_id, actor=str(row["actor_ref"] or ""), message_id=message_id,
                completed_at=iso_time(finished),
                business_ref=str(repository.message_business_ref(resident_id, message_id) or "")[:500],
            ).to_payload())
        except (KeyError, ValueError):
            continue
    return facts
