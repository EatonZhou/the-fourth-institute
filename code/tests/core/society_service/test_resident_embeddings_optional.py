"""Resident discovery keeps lexical search available without local model packages.

:module: resident.identity
"""

from types import SimpleNamespace

from management_portal.society_service.resident_context import service as service_module
from management_portal.society_service.resident_context.worker import ResidentContextWorker


def test_lexical_search_and_summary_worker_continue_without_embeddings(monkeypatch) -> None:
    """向量功能不可用时 Resident 搜索按词语检索，worker 不做向量计算"""

    def unexpected_embedding(*_args) -> None:
        raise AssertionError("embedding work must stay disabled")

    store = SimpleNamespace(
        documents=lambda _ids: [{"resident_id": "resident_aaaaaaaaaaaa", "title": "Alpha"}],
        claim_embedding_job=unexpected_embedding,
        recover_running_embeddings=lambda: None,
        recover_expired_leases=lambda: None,
        discard_inactive_jobs=lambda: None,
        enqueue_embedding_backfill=unexpected_embedding,
    )
    source = SimpleNamespace(authorized_resident_ids=lambda _actor, ids: set(ids))
    context = service_module.ResidentContext(store=store, source=source)

    result = context.search(actor="test", query="Alpha")
    assert result["retrieval"] == "lexical"
    assert result["results"][0]["resident_id"] == "resident_aaaaaaaaaaaa"
    ResidentContextWorker(context, holder="test:optional")._take_over()
