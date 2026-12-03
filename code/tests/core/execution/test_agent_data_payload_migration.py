"""
:module: platform.data
"""
from __future__ import annotations

from management_portal.execution.agent_data.data_store import AgentDataStore


def test_review_reads_payload_body_and_following_input():
    """Harness 评审包从 AgentData 读取请求、最终回答正文、下一条用户输入及间隔秒数"""
    from management_portal.execution.harness.evolution_evaluation import TurnOutcome, _review_packet

    data = AgentDataStore()
    data.ensure_agent("review-agent")
    for eid, start in (("review-first", "2026-10-11T18:00:00Z"), ("review-next", "2026-10-11T18:01:00Z")):
        data.begin_execution(execution_id=eid, agent_id="review-agent", actor_ref="resident", provider="codex", started_at=start)
    data.put_segment(segment_type="input", content="<user-message>request</user-message>", execution_id="review-first")
    def model(identity, phase, text):
        return data.put_segment(segment_type="model", content=text, execution_id="review-first",
                                metadata={"kind": phase, "message": {"role": "agent", "message_id": identity,
                                          "reply_to_message_id": "request", "parts": [{"type": "text"}]}})

    answer = model("answer", "commentary", "answer " * 3000)
    earlier = model("earlier", "final_answer", "intermediate answer")
    data.append_agent_segments("review-agent", [earlier, answer], actor_ref="resident")
    model("orphan", "final_answer", "uncirculated answer")
    data.put_segment(segment_type="input", content="<user-message>follow up</user-message>", execution_id="review-next")
    data.finish_execution("review-first", status="completed", finished_at="2026-10-11T18:00:30Z")
    turn = TurnOutcome(execution_id="review-first", provider="codex", cell="codex/general", arm="champion", version=1,
                       origin="user", agent_id="review-agent", status="completed", failure_kind="none", input_tokens=1,
                       uncached_input_tokens=1, output_tokens=1, provider_latency_ms=1, quality="unknown", recorded_at=0)
    packet = _review_packet(turn)
    assert packet["request"] == "request"
    assert packet["answer"].startswith("answer " * 100)
    assert packet["next_message"] == "follow up"
    assert packet["next_message_after_seconds"] == 30


def test_harness_execution_facts_are_read_only_and_reflect_current_status():
    data = AgentDataStore()
    data.ensure_agent("harness-owner")
    data.begin_execution(execution_id="harness-snapshot", agent_id="harness-owner",
                         actor_ref="resident", provider="codex", started_at="2026-10-11T18:00:00Z")
    data.finish_execution("harness-snapshot", status="completed", finished_at="2026-10-11T18:01:00Z")
    with data.database.read() as connection:
        view = connection.execute(
            "SELECT is_updatable, is_insertable_into FROM information_schema.views "
            "WHERE table_schema=current_schema() AND table_name='harness_execution_facts'"
        ).fetchone()
        row = connection.execute(
            "SELECT actor_ref, agent_id, status FROM harness_execution_facts WHERE execution_id=%s",
            ("harness-snapshot",),
        ).fetchone()
    assert dict(view) == {"is_updatable": "NO", "is_insertable_into": "NO"}
    assert dict(row) == {"actor_ref": "resident", "agent_id": "harness-owner", "status": "completed"}
