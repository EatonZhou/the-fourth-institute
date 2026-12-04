"""Shared test fixtures for resident context."""

from __future__ import annotations
import math
import pytest
from management_portal.society_service.resident_context.service import ResidentContext, Settings
from management_portal.society_service.resident_context.store import ResidentContextStore


A, B, C = "resident_aaaaaaaaaaaa", "resident_bbbbbbbbbbbb", "resident_cccccccccccc"


WRITER = "resident_fbaf22f40dc6"


def _record(resident_id: str, title: str, description: str = "") -> dict:
    return {"resident_id": resident_id, "title": title, "lineage_id": "lineage_aaaaaaaaaaaa",
            "lineage_title": "Portal", "lineage_description": description, "status": "active"}


def _turn(index: int, request: str, reply: str, state: str = "completed") -> list[dict]:
    turn = f"msg_in_{index}"
    return [
        {"id": turn, "role": "user", "kind": "user_request", "turn_id": turn, "runtime_status": state,
         "content": request, "created_at": f"2026-10-05T00:0{index}:00Z"},
        *([{"id": f"msg_out_{index}", "role": "assistant", "kind": "final_answer", "turn_id": turn,
            "runtime_status": state, "content": reply, "created_at": f"2026-10-05T00:0{index}:30Z"}]
          if state == "completed" else []),
    ]


class FakeSource:
    def __init__(self) -> None:
        self.records = [_record(A, "Lineage 页面 Preview", "PDF 预览"), _record(B, "Chat composer", "对话框输入")]
        self.conversations: dict[str, dict] = {}
        self.visible: set[str] | None = None
        self.removed: set[str] = set()

    def removed_resident_ids(self, resident_ids: list[str]) -> set[str]:
        return self.removed.intersection(resident_ids)

    def converse(self, resident_id: str, messages: list[dict], cursor: int) -> None:
        self.conversations[resident_id] = {
            "resident_id": resident_id, "cursor": cursor, "messages": messages, "fingerprint": f"fp{cursor}",
        }

    def discover(self) -> list[dict]:
        return list(self.records)

    def conversation_snapshot(self, resident_id: str) -> dict:
        return self.conversations.get(resident_id) or {
            "resident_id": resident_id, "cursor": 0, "messages": [], "fingerprint": "empty",
        }

    def authorized_resident_ids(self, actor: str, resident_ids: list[str]) -> set[str]:
        return {rid for rid in resident_ids if self.visible is None or rid in self.visible}


class FakeEmbedder:
    """Bag-of-characters vectors: deterministic, normalized, topic-sensitive."""

    model_version = "test-embedder"

    def embed_query(self, text: str) -> list[float]:
        return self.embed_document(text)

    def embed_document(self, text: str) -> list[float]:
        vector = [0.0] * 64
        for character in str(text or "").casefold():
            vector[ord(character) % 64] += 1.0
        norm = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [value / norm for value in vector]


def claim_tasks(store, kind, limit):
    from management_common.tasks import store as tasks
    with store.transaction() as connection:
        from management_portal.society_service.resident_context.tasks import table
        candidates = connection.execute(f"""SELECT task_id FROM {table()} WHERE kind=%s AND state='queued'
            AND next_attempt_at<=now() ORDER BY created_at,task_id LIMIT %s""",(kind,limit)).fetchall()
        return [row for item in candidates if (row := tasks.claim_one(connection,'test-scanner',kind,
                item['task_id'],owner_service='SocietyService',lease_seconds=60))]



def prepare_due(context, limit=10):
    from management_portal.society_service.resident_context import tasks as work
    return [context.prepare(work.project(row)) for row in claim_tasks(context.store,work.SUMMARY,limit)]


def process_one_embedding(context):
    from management_portal.society_service.resident_context import tasks as work
    if not context.embeddings_available:
        return None
    jobs = claim_tasks(context.store,work.EMBEDDING,1)
    if not jobs:
        return None
    result = context.embed(jobs[0]['payload'])
    with context.store.transaction() as connection:
        work.tasks.finish(connection,jobs[0])
    return result


@pytest.fixture
def context() -> ResidentContext:
    return ResidentContext(
        store=ResidentContextStore(), source=FakeSource(), embedder=FakeEmbedder(),
        settings=Settings(debounce_seconds=0, max_job_attempts=2, evidence_budget_chars=10_000),
    )


def _summarize(context: ResidentContext, resident_id: str, focus: str) -> dict:
    """Write a summary for ``resident_id`` the way the duty holder does."""

    prepare_due(context, limit=10)
    claimed = context.claim_summary_jobs(WRITER, limit=10)["jobs"]
    claim = next(job for job in claimed if job["resident_id"] == resident_id)
    for other in claimed:
        if other is not claim:
            context.release_summary_job(WRITER, other["claim_id"], "not in this test")
    return context.submit_summary(
        WRITER, claim["claim_id"], {"current_focus": focus, "primary_ownership": [focus]},
        model_version=f"{WRITER}:codex:gpt-test:medium", account_id="zero",
    )
