"""Shared test fixtures for effect unknown outcome hold."""

from __future__ import annotations
from management_portal.hatg import routing
from management_portal.permission_system.access.portal_access_control import get_portal_access_store
from management_portal.society_service.lineage import domain as lineage_domain, human_notifications as lineage_human_notifications, program_backlog as lineage_program_backlog, program_runtime as runtime; from management_portal.society_service import outward_messages
from tests.support.effect_script_test_support import _Outcome
from tests.support.isa_audit_g4_test_support import event_wire, make_lineage, source
from tests.support.lineage_primitives_test_support import ACTOR, primitive_store  # noqa: F401


EFFECT = "effect_aaaaaaaaaaaa"


WIRE = "wire_start"


SOURCE = "event_source_start"


def _receipt(*, replayed: bool, code: str = "instruction.failed", commit_state: str = "unknown") -> _Outcome:
    outcome = _Outcome("failed", error={
        "code": code, "message": "执行已中断，业务结果未获确认", "retryable": False, "commit_state": commit_state,
    }, instruction_id="inst_unknown_hold")
    outcome.replayed = replayed
    return outcome


ASKED: list[dict] = []


def _setup(monkeypatch, answers, script="GetLineage"):
    calls: list[str] = []
    ASKED.clear()

    def post(resident_id, users, text, **kwargs):
        ASKED.append({"leader": resident_id, "recipients": users, "text": text, **kwargs})
        return {"unreached": []}

    monkeypatch.setattr(outward_messages, "post_platform_notice", post)

    def execute(call, context, instruction_id="", *, scope):
        assert scope == "script"
        calls.append(call["instruction"])
        answer = answers[min(len(calls), len(answers)) - 1]
        return answer() if callable(answer) else answer

    monkeypatch.setattr(routing, "execute", execute)
    get_portal_access_store().upsert_user(ACTOR, actor="portal", status="active")
    lineage = make_lineage(
        [source(), {"id": EFFECT, "kind": "effect", "config": {"script": script, "failure_recipients": [ACTOR]}}],
        [{**event_wire({"unavailable_policy": "queue"}), "target": EFFECT}],
    )
    return lineage["lineage_id"], calls


def _pending(lineage_id: str) -> list[dict]:
    return list((runtime.read_runtime(lineage_id)["event_wires"].get(WIRE) or {}).get("pending_events") or [])


def _drain(lineage_id: str) -> dict:
    return lineage_program_backlog.drain_event_backlog(
        lineage_id, ACTOR, authority=lineage_domain._program_control_authority(),
    )


def _asked(lineage_id: str) -> list[dict]:
    """Requests written in the Leader's name (by message ID) and Lineage notifications."""
    written = {item["message_id"]: item for item in ASKED}
    notices = [{"text": item["title"] + "\n\n" + item["message"], **item}
               for group in lineage_human_notifications.list_actor_notifications(ACTOR, [lineage_id])
               for item in group["notifications"]]
    return [*written.values(), *notices]
