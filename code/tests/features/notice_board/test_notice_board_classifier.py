"""
:module: platform.core
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import pytest


from management_portal.features.notice_board.backend import NoticeBoardBackend
from management_portal.features.notice_board.classifier import NoticeBoardClassifier
from management_portal.features.notice_board import classification_store

def put_classification(post_id, item):
    with classification_store.writer() as writer:
        classification_store.tasks.enqueue(writer.connection, kind=classification_store.TASK_KIND,
            task_id=post_id, subject=post_id, actor="portal", payload=classification_store.parts(item)[0])
        writer.put(post_id, item)


def install_observer(monkeypatch, observer):
    from management_portal.features.notice_board import classifier as module
    monkeypatch.setattr(module, "observe_invocation", observer)


def seed_job(status="submitted", **extra):
    item = {"post_id": "notice_test", "status": status,
            "resident_id": "resident_test", "lineage_id": "lineage_test",
            "message_id": "msg_test", "last_error": "", "updated_at": "original",
            "created_at": "2026-01-01", **extra}
    put_classification(item["post_id"], item)
    return classification_store.get(item["post_id"])


def snapshot():
    return classification_store.documents()


def test_waiting_input_has_no_error_or_registry_write(monkeypatch):
    """等待中的原输入不改写任务、时间戳或集合版本，也不提交新输入。"""
    seed_job()
    classifier = NoticeBoardClassifier(SimpleNamespace())
    before = snapshot()
    observed = []
    def observe(**kwargs):
        observed.append(kwargs)
        return {"input_state": {"state": "running"}, "result": None}
    install_observer(monkeypatch, observe)
    classifier._reconcile(classifier.items()["notice_test"])
    assert snapshot() == before
    assert observed == [{"actor": "portal", "resident_id": "resident_test",
                         "message_id": "msg_test", "lineage_id": "lineage_test"}]


def test_repeated_error_is_stable_but_changed_error_and_recovery_are_saved(monkeypatch):
    """相同观察错误不刷新版本；错误变化和恢复等待都保留一次可见变化。"""
    item = seed_job()
    classifier = NoticeBoardClassifier(SimpleNamespace())
    problem = ["transport unavailable"]
    def observe(**kwargs):
        raise OSError(problem[0])
    install_observer(monkeypatch, observe)
    classifier._reconcile(item)
    failed = snapshot()
    classifier._reconcile(item)
    assert snapshot() == failed
    problem[0] = "permission denied"
    classifier._reconcile(item)
    assert snapshot()[item["post_id"]]["updated_at"] != failed[item["post_id"]]["updated_at"]
    assert classifier.items()[item["post_id"]]["last_error"] == problem[0]
    install_observer(monkeypatch, lambda **kwargs: {"input_state": {"state": "running"}, "result": None})
    classifier._reconcile(item)
    assert classifier.items()[item["post_id"]]["last_error"] == ""


@pytest.mark.parametrize("outcome", ["pending", "transport"])
def test_workflow_observation_does_not_persist_poll_deadlines(monkeypatch, outcome):
    """未确认流程保留原路径，重复等待或同一错误不重写重试时间、不重触发。"""
    from management_portal.features.notice_board import classifier as module
    handle = {"event_id": "event_original", "trigger_path_id": "trigger_original"}
    item = seed_job("workflow_pending", workflow_handle=handle, retry_after=90)
    classifier = NoticeBoardClassifier(SimpleNamespace())
    def observe(original, **kwargs):
        assert original["event_id"] == "event_original"
        assert kwargs == {"actor": "portal", "entry": "system"}
        if outcome == "pending":
            raise module.WorkflowPending(handle, {})
        raise OSError("transport unavailable")
    monkeypatch.setattr(module, "WorkflowBindings", lambda: SimpleNamespace(observe=observe))
    classifier._observe_workflow(item)
    first = snapshot()
    classifier._observe_workflow(classifier.items()[item["post_id"]])
    assert snapshot() == first
    assert "retry_after" not in classifier.items()[item["post_id"]]


def test_same_state_update_does_not_advance_timestamp_or_revision():
    """只有语义状态变化才能保存，新时间戳自身不构成业务变化。"""
    seed_job()
    worker = NoticeBoardClassifier(SimpleNamespace())
    before = snapshot()
    worker._update_item("notice_test", status="submitted", last_error="")
    assert snapshot() == before


def test_restart_observes_original_and_expiry_is_terminal(monkeypatch):
    item = seed_job()
    seen = []
    def observe(**kwargs):
        seen.append(kwargs["message_id"])
        raise TimeoutError("waiting")
    install_observer(monkeypatch, observe)
    for _ in range(2):
        worker = NoticeBoardClassifier(SimpleNamespace(), poll_seconds=5)
        with pytest.raises(RuntimeError, match="waiting"):
            worker.run(item["post_id"], {})
    worker.expire(item["post_id"], {}, "deadline")
    before = snapshot()
    worker.expire(item["post_id"], {}, "deadline again")
    assert worker.run(item["post_id"], {}) is None
    assert snapshot() == before
    assert seen == [item["message_id"]] * 2
    assert worker.items()[item["post_id"]]["last_error"] == "deadline"


def test_completed_classification_clears_previous_observation_error(monkeypatch):
    """一次原输入恢复完成后分类可见，旧观察错误不残留在完成状态。"""
    item = seed_job(last_error="old transport failure", source_fingerprint="original")
    applied = []
    worker = NoticeBoardClassifier(SimpleNamespace(
        apply_automatic_category=lambda *args, **kwargs: applied.append((args, kwargs)) or {"status": "updated"}))
    install_observer(monkeypatch, lambda **kwargs: {"result": {"message": '{"category":"request"}'}})
    worker._reconcile(item)
    current = worker.items()[item["post_id"]]
    assert current["status"] == "completed"
    assert current["last_error"] == ""
    assert applied == [((item["post_id"],), {"expected_fingerprint": "original", "category": "request"})]


def test_workflow_terminal_failure_keeps_newly_resolved_provenance(monkeypatch):
    """观察到原流程确定失败时保存新的失败回执，保留原事件且不再提交。"""
    from management_portal.features.notice_board import classifier as module
    original = {"event_id": "event_original", "trigger_path_id": "path_original"}
    item = seed_job("workflow_pending", workflow_handle=original)
    failure = module.WorkflowFailed(original, {"instruction_id": "inst_original", "submission_reason": "denied"})
    def observe(*args, **kwargs):
        raise failure
    monkeypatch.setattr(module, "WorkflowBindings", lambda: SimpleNamespace(observe=observe))
    worker = NoticeBoardClassifier(SimpleNamespace())
    worker._observe_workflow(item)
    current = worker.items()[item["post_id"]]
    assert current["status"] == "failed"
    assert current["workflow_handle"] == {key: failure.handle[key] for key in ("event_id", "trigger_path_id", "instruction_id")}
    assert current["last_error"] == str(failure)


def test_workflow_acceptance_continues_same_input_without_submit(monkeypatch):
    """等待流程取得原输入后只观察该输入，不重新投递。"""
    from management_portal.features.notice_board import classifier as module
    item = seed_job("workflow_pending", workflow_handle={"event_id": "event_original"})
    receipt = {"resident_id": "resident_test", "lineage_id": "lineage_test", "message_id": "msg_original",
               "event_id": "event_original", "trigger_path_id": "path_original"}
    monkeypatch.setattr(module, "WorkflowBindings", lambda: SimpleNamespace(observe=lambda *args, **kwargs: receipt))
    def no_submit(*args, **kwargs):
        raise AssertionError("must not submit again")
    worker = NoticeBoardClassifier(SimpleNamespace(), deliver=no_submit, poll_seconds=5)
    observed = []
    def observe(**kwargs):
        observed.append(kwargs["message_id"])
        return {"result": None}
    install_observer(monkeypatch, observe)
    assert worker.run(item["post_id"], {}) == 5
    assert worker.items()[item["post_id"]]["message_id"] == "msg_original"
    assert worker.run(item["post_id"], {}) == 5
    assert observed == ["msg_original"]


def test_classifier_hands_the_post_to_the_configured_resident_and_corrects_category(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """分类器把帖子交给配置的分类 Resident，并按其回复更正帖子分类"""
    from management_portal.features.notice_board import classifier as module

    board = NoticeBoardBackend()
    created = board.create_post(
        "alice",
        "希望增加 CLI 版本",
        "这是一个新的 Portal 功能建议。",
        "chat",
    )
    install_observer(monkeypatch, lambda **_kwargs: {"result": {"message": '```json\n{"category":"request"}\n```'}})
    deliveries = []

    def deliver(text, **kwargs):
        deliveries.append({"text": text, **kwargs})
        return {"resident_id": "resident_classifier", "lineage_id": "lineage_classifier", "message_id": "msg_classifier"}

    classifier = NoticeBoardClassifier(board, deliver=deliver, poll_seconds=0.01)

    post_id = created["post"]["post_id"]
    assert classifier.run(post_id, {}) == classifier.poll_seconds
    assert len(deliveries) == 1
    request = deliveries[0]
    assert request["actor"] == "portal"
    assert request["business_ref"] == f"notice-category:{created['post']['post_id']}"
    assert "希望增加 CLI 版本" in request["text"]

    assert classifier.run(post_id, {}) is None
    post = board.get_post("alice", created["post"]["post_id"])["post"]
    assert post["category"] == "request"
    assert classifier.items()[post["post_id"]]["status"] == "completed"


def test_classifier_does_not_override_a_post_edited_after_enqueue(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """帖子入队后被作者编辑时，分类器不覆盖作者的分类并把任务标为过期"""
    board = NoticeBoardBackend()
    created = board.create_post("alice", "First title", "Initial body", "other")
    post_id = created["post"]["post_id"]
    classifier = NoticeBoardClassifier(
        board,
        deliver=lambda duty, text, **kwargs: {"resident_id": "resident_classifier", "message_id": "msg_classifier"},
    )
    board.update_post("alice", post_id, "Updated title", "Updated body", "chat")

    assert classifier.run(post_id, {}) is None
    assert board.get_post("alice", post_id)["post"]["category"] == "chat"
    assert classifier.items()[post_id]["status"] == "stale"


def test_classifier_rejects_categories_outside_notice_board_contract() -> None:
    """分类器拒绝公告板分类之外的类别"""
    try:
        NoticeBoardClassifier._parse_category('{"category":"announcement"}')
    except ValueError as exc:
        assert "invalid category" in str(exc)
    else:
        raise AssertionError("invalid classifier category was accepted")


def test_classifier_observes_same_input_and_terminates_actual_failure(tmp_path, monkeypatch, subtests):
    """分类器继续观察同一条输入，观察超时保持已提交，输入失败或取消时终止任务"""
    from management_portal.features.notice_board import classifier as module
    from management_portal.society_service.resident.handoff import ResidentInputTerminated
    for index, failure in enumerate((TimeoutError("observation budget"), ResidentInputTerminated({"state": "failed", "error": {"message": "provider failed"}}),
                    ResidentInputTerminated({"state": "cancelled"}))):
        with subtests.test(failure=type(failure).__name__, status=getattr(failure, "status", "submitted")):
            board = NoticeBoardBackend()
            classifier = NoticeBoardClassifier(board)
            item = {"post_id": f"notice_test_{index}", "status": "submitted", "resident_id": "resident_test",
                    "lineage_id": "lineage_test", "message_id": "msg_test"}
            put_classification(item["post_id"], item)
            def observe(**kwargs):
                assert kwargs["message_id"] == "msg_test"
                raise failure
            install_observer(monkeypatch, observe)
            classifier._reconcile(classification_store.get(item["post_id"]))
            actual = classifier.items()[item["post_id"]]
            assert actual["status"] == getattr(failure, "status", "submitted")
            assert actual["message_id"] == "msg_test"


def test_post_and_task_roll_back_together_and_reads_do_not_initialize(monkeypatch):
    from management_portal.resources import business_tasks_store

    board = NoticeBoardBackend()
    original = classification_store.tasks.enqueue
    def fail_after_insert(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("simulate rollback")
    monkeypatch.setattr(classification_store.tasks, "enqueue", fail_after_insert)
    with pytest.raises(RuntimeError, match="simulate rollback"):
        board.create_post("alice", "title", "body", "chat")
    assert board.list_posts("alice")["post_count"] == 0
    assert classification_store.documents() == {}
    with classification_store.database().readonly_snapshot() as connection:
        assert connection.execute("SELECT 1 FROM read_initialization").fetchone() is None
    with business_tasks_store.database().readonly_snapshot() as connection:
        assert connection.execute("SELECT 1 FROM tasks WHERE kind=%s",
                                  (classification_store.TASK_KIND,)).fetchone() is None


def test_migration_retains_original_deadline_and_dispatches_expiry(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from management_portal.features.notice_board import classifier, feature
    from management_portal.features.registry import _load
    from management_portal.resources import business_tasks_store

    callbacks = {}
    monkeypatch.setattr(classifier.business_tasks, "register",
                        lambda kind, run, expire: callbacks.update({kind: (run, expire)}))
    _load(feature.FEATURE["contributions"]["business_tasks.handlers"])()
    from scripts.migrations.unified_tasks_notice import migrate
    from psycopg.types.json import Jsonb
    created = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with classification_store.database().transaction() as connection:
        connection.execute("CREATE TABLE classification_jobs(post_id text primary key, status text, revision bigint, document_json jsonb)")
        for status in ("submitted", "completed"):
            item = {"post_id": "notice_" + status, "status": status, "created_at": created.isoformat(),
                    "source_fingerprint": "original", "source_revision": 8, "message_id": "original_input", "attempts": 2}
            connection.execute("INSERT INTO classification_jobs VALUES(%s,%s,1,%s)", (item["post_id"], status, Jsonb(item)))
        assert migrate(connection.raw) == 2
        assert migrate(connection.raw) == 0
    with business_tasks_store.database().readonly_snapshot() as connection:
        rows = list(connection.execute("SELECT task_id,deadline_at,state FROM tasks WHERE kind=%s ORDER BY task_id",
                                       (classification_store.TASK_KIND,)))
    assert [(row["task_id"], row["state"]) for row in rows] == [("notice_completed","succeeded"),("notice_submitted","queued")]
    assert all(row["deadline_at"] == created + timedelta(days=1) for row in rows)
    restored = classification_store.get("notice_submitted")
    assert restored["message_id"] == "original_input" and restored["attempts"] == 2
    assert restored["revision"] == 1 and restored["source_revision"] == 8
    run, expire = callbacks[classification_store.TASK_KIND]
    expire("notice_submitted", {}, "deadline exceeded")
    assert run("notice_submitted", {}) is None
    assert classification_store.get("notice_submitted")["status"] == "failed"


def test_expiry_wins_over_an_inflight_category_result(monkeypatch):
    board = NoticeBoardBackend()
    post_id = board.create_post("alice", "title", "body", "chat")["post"]["post_id"]
    worker = NoticeBoardClassifier(board)
    worker._update_item(post_id, status="submitted", resident_id="resident_test",
                        message_id="msg_test", lineage_id="lineage_test")
    def observe(**kwargs):
        worker.expire(post_id, {}, "deadline")
        return {"result": {"message": '{"category":"bug"}'}}
    install_observer(monkeypatch, observe)
    assert worker.run(post_id, {}) is None
    assert board.get_post("alice", post_id)["post"]["category"] == "chat"
    assert classification_store.get(post_id)["last_error"] == "deadline"


def test_historical_conflict_rolls_back_before_retiring_records():
    from datetime import datetime, timezone
    from psycopg.types.json import Jsonb
    from scripts.migrations.unified_tasks_web import migrate

    now = datetime.now(timezone.utc).isoformat()
    with classification_store.database().transaction() as connection:
        connection.execute("CREATE TABLE classification_jobs(post_id text primary key,status text,revision bigint,document_json jsonb)")
        for post_id in ("a", "b"):
            item = {"post_id": post_id, "status": "workflow_pending", "workflow_handle": {"event_id": post_id},
                    "source_fingerprint": "original", "created_at": now}
            connection.execute("INSERT INTO classification_jobs VALUES (%s,%s,1,%s)",
                               (post_id, item["status"], Jsonb(item)))
        classification_store.tasks.enqueue(connection, kind=classification_store.TASK_KIND, task_id="b",
                                           subject="other-post", actor="portal", payload={})
        with pytest.raises(ValueError, match="Conflicting"):
            migrate(connection.raw)
        assert connection.execute("SELECT count(*) FROM classification_jobs").fetchone()[0] == 2
        assert classification_store.tasks.read_task(connection, classification_store.TASK_KIND, "a") is None


@pytest.mark.parametrize("expired", [False, True], ids=["replaced-claim", "passed-deadline"])
def test_replaced_worker_cannot_apply_category(monkeypatch, expired):
    board = NoticeBoardBackend()
    post_id = board.create_post("alice", "title", "body", "chat")["post"]["post_id"]
    worker = NoticeBoardClassifier(board)
    worker._update_item(post_id, status="submitted", message_id="msg_old", resident_id="resident_test")
    with classification_store.database().transaction() as db:
        db.execute(f"""UPDATE {classification_store.table()} SET state='running', attempts=2, lease_owner='new',
                       lease_until=clock_timestamp()+interval '1 minute',
                       deadline_at=CASE WHEN %s THEN clock_timestamp() ELSE deadline_at END
                       WHERE kind=%s AND task_id=%s""", (expired, classification_store.TASK_KIND, post_id))
    monkeypatch.setattr(classification_store.tasks, "current_attempt", lambda: {
        "kind": classification_store.TASK_KIND, "task_id": post_id,
        "lease_owner": "new" if expired else "old", "attempts": 2 if expired else 1, "state": "running"})
    install_observer(monkeypatch, lambda **kw: {"result": {"message": '{"category":"bug"}'}})
    worker._reconcile(classification_store.get(post_id))
    assert board.get_post("alice", post_id)["post"]["category"] == "chat"
    assert classification_store.get(post_id)["status"] == "submitted"


def test_category_and_notice_receipt_commit_before_projection(monkeypatch):
    from management_portal.features.notice_board import backend

    board = NoticeBoardBackend()
    post_id = board.create_post("alice", "title", "body", "chat")["post"]["post_id"]
    worker = NoticeBoardClassifier(board)
    worker._update_item(post_id, status="submitted", message_id="msg_classify", resident_id="resident_test")
    install_observer(monkeypatch, lambda **kw: {"result": {"message": '{"category":"bug"}'}})
    published = []
    monkeypatch.setattr(backend, "publish_local_projection_change", lambda *a, **kw: published.append(a))
    with monkeypatch.context() as patch:
        def fail_receipt(*args):
            raise RuntimeError("receipt unavailable")
        patch.setattr(classification_store.Writer, "put", fail_receipt)
        with pytest.raises(RuntimeError, match="receipt unavailable"):
            worker.run(post_id, {})
    assert board.get_post("alice", post_id)["post"]["category"] == "chat"
    assert classification_store.get(post_id)["status"] == "submitted"
    assert published == []
    assert worker.run(post_id, {}) is None
    assert board.get_post("alice", post_id)["post"]["category"] == "bug"
    assert classification_store.get(post_id)["status"] == "completed"
    assert published == [("notice-board", post_id)]
