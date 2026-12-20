"""
:module: platform.core
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from management_portal.features.notice_board import backend as notice_board_backend
from management_portal.features.notice_board.backend import NoticeBoardBackend
from management_portal.features.notice_board.store import database


@pytest.fixture(autouse=True)
def permission_projection(monkeypatch):
    monkeypatch.setattr(NoticeBoardBackend, "_sync_permissions", staticmethod(lambda *_args, **_kwargs: None))


def test_posts_are_summarized_and_sorted_by_latest_activity_contracts(monkeypatch, tmp_path, subtests, isolated_portal_case):
    """公告板按最新活动排序帖子摘要，提及跟随最新帖子或回复，作者编辑不丢讨论状态"""
    with subtests.test(contract='test_posts_are_summarized_and_sorted_by_latest_activity'), isolated_portal_case() as case_path:
        with monkeypatch.context() as monkeypatch:
            tmp_path = case_path
            timestamps = iter(
                [
                    "2026-08-02T10:00:00+08:00",
                    "2026-08-02T11:00:00+08:00",
                    "2026-08-02T12:00:00+08:00",
                ]
            )
            monkeypatch.setattr(notice_board_backend, "_now_iso", lambda: next(timestamps))
            backend = NoticeBoardBackend()

            first = backend.create_post("alice", "First post", "First body")
            backend.create_post("bob", "Second post", "Second body")
            backend.add_reply(
                "charlie",
                first["post"]["post_id"],
                "This makes the first post current.",
            )

            with monkeypatch.context() as read_only:
                def forbid_writer(*args, **kwargs):
                    raise AssertionError("snapshot read entered the serialized writer")
                read_only.setattr(backend.posts, "transaction", forbid_writer)
                read_only.setattr(backend, "_thread_lock", None)
                listed = backend.list_posts("reader")
                backend.mention_events("reader")
                detail = backend.get_post("reader", first["post"]["post_id"])
            assert [post["title"] for post in listed["posts"]] == [
                "First post",
                "Second post",
            ]
            assert "content" not in listed["posts"][0]
            assert listed["posts"][0]["reply_count"] == 1

            assert detail["post"]["content"] == "First body"
            assert detail["post"]["replies"][0]["floor"] == 1
            assert detail["post"]["replies"][0]["author"] == "charlie"

            backend.delete_reply(
                "charlie",
                first["post"]["post_id"],
                detail["post"]["replies"][0]["reply_id"],
            )
            assert [post["title"] for post in backend.list_posts("reader")["posts"]] == [
                "Second post",
                "First post",
            ]
    with subtests.test(contract='test_notice_board_mentions_follow_latest_post_or_reply_event'), isolated_portal_case() as case_path:
        with monkeypatch.context() as monkeypatch:
            tmp_path = case_path
            published: list[tuple[str, str, dict]] = []
            monkeypatch.setattr(
                notice_board_backend,
                "publish_projection_change",
                lambda projection, target_id, **kwargs: published.append(
                    (projection, target_id, kwargs)
                ),
            )
            backend = NoticeBoardBackend()
            created = backend.create_post("alice", "Status", "Please review this, @bob.")
            post_id = created["post"]["post_id"]

            bob_events = backend.mention_events("BOB")
            assert len(bob_events) == 1
            assert bob_events[0]["post_id"] == post_id
            assert bob_events[0]["context"] == "post"
            assert backend.mention_events("alice") == []
            assert published[-1][0] == "agent-conversation-index"
            assert published[-1][1] == post_id

            initial_event_id = bob_events[0]["event_id"]
            backend.update_post("alice", post_id, "Renamed status", "Please review this, @bob.")
            assert backend.mention_events("bob")[0]["event_id"] == initial_event_id

            backend.add_reply("charlie", post_id, "@bob I added the requested details.")
            bob_events = backend.mention_events("bob")
            assert len(bob_events) == 1
            assert bob_events[0]["context"] == "reply"
            assert bob_events[0]["author"] == "charlie"

            reply_id = backend.get_post("charlie", post_id)["post"]["replies"][0]["reply_id"]
            backend.delete_reply("charlie", post_id, reply_id)
            assert backend.mention_events("bob")[0]["context"] == "post"

            backend.update_post("alice", post_id, "Status", "No mention now.")
            assert backend.mention_events("bob") == []
    with subtests.test(contract='test_authors_can_edit_post_title_and_content_without_losing_thread_state'), isolated_portal_case() as case_path:
        with monkeypatch.context() as monkeypatch:
            tmp_path = case_path
            timestamps = iter([
                "2026-08-16T10:00:00+08:00",
                "2026-08-16T10:30:00+08:00",
                "2026-08-16T11:00:00+08:00",
                "2026-08-16T11:30:00+08:00",
            ])
            monkeypatch.setattr(notice_board_backend, "_now_iso", lambda: next(timestamps))
            backend = NoticeBoardBackend()
            created = backend.create_post("alice", "Original title", "Original body")
            post_id = created["post"]["post_id"]
            reply = backend.add_reply("bob", post_id, "Keep this reply")
            reply_id = reply["post"]["replies"][0]["reply_id"]
            backend.update_marks("CASE-A", post_id, pinned=True)

            updated = backend.update_post(
                "bob",
                post_id,
                "  Revised\n title  ",
                "Revised body",
            )["post"]

            assert updated["title"] == "Revised title"
            assert updated["content"] == "Revised body"
            assert updated["edited_at"] == "2026-08-16T11:30:00+08:00"
            assert updated["updated_at"] == updated["edited_at"]
            assert updated["pinned"] is True
            assert updated["can_edit"] is True
            assert [item["reply_id"] for item in updated["replies"]] == [reply_id]
            assert backend.get_post("reader", post_id)["post"]["can_edit"] is True

            after_reply_delete = backend.delete_reply("bob", post_id, reply_id)["post"]
            assert backend._parse_datetime(after_reply_delete["updated_at"]) == backend._parse_datetime(updated["edited_at"])
            reloaded = NoticeBoardBackend().get_post("alice", post_id)["post"]
            assert reloaded["title"] == "Revised title"
            assert reloaded["content"] == "Revised body"
            assert backend._parse_datetime(reloaded["edited_at"]) == backend._parse_datetime(updated["edited_at"])


def test_notice_board_pinning_content_and_read_state_contracts(tmp_path, subtests, isolated_portal_case):
    """公告板置顶不限定管理员名单，帖子内容与分类经校验后持久化，未读状态按用户跟踪"""
    with subtests.test(contract='test_a_admin_actions_do_not_require_fixed_names'), isolated_portal_case() as case_path:
        tmp_path = case_path
        backend = NoticeBoardBackend()
        older = backend.create_post("alice", "Older", "Body")
        backend.create_post("bob", "Newer", "Body")

        assert backend.update_marks("alice", older["post"]["post_id"], pinned=True)["post"]["pinned"]

        pinned = backend.update_marks("CASE-A", older["post"]["post_id"], pinned=True)
        assert pinned["post"]["pinned"] is True
        assert pinned["post"]["pinned_by"] == "CASE-A"
        assert backend.list_posts("reader")["posts"][0]["title"] == "Older"

        unpinned = backend.update_marks("tfi", older["post"]["post_id"], pinned=False)
        assert unpinned["post"]["pinned"] is False
        assert unpinned["post"]["pinned_by"] == ""
    with subtests.test(contract='test_notice_board_validates_content_and_persists'), isolated_portal_case() as case_path:
        tmp_path = case_path
        backend = NoticeBoardBackend()

        with pytest.raises(ValueError, match="post title required"):
            backend.create_post("alice", " ", "Body")
        with pytest.raises(ValueError, match="reply content required"):
            created = backend.create_post("alice", "Post", "Body")
            backend.add_reply("bob", created["post"]["post_id"], " ")

        reloaded = NoticeBoardBackend().list_posts("reader")
        assert reloaded["post_count"] == 1
        assert reloaded["posts"][0]["title"] == "Post"
        assert reloaded["content_signature"]
    with subtests.test(contract='test_notice_board_categories_are_validated_and_legacy_posts_use_other'), isolated_portal_case() as case_path:
        tmp_path = case_path
        backend = NoticeBoardBackend()

        created = backend.create_post("alice", "Broken filter", "Details", "bug")
        assert created["post"]["category"] == "bug"
        assert created["post"]["category_label"] == "Bug"
        with pytest.raises(ValueError, match="invalid notice board category"):
            backend.create_post("alice", "Unknown", "Details", "unsupported")

        updated = backend.update_post(
            "alice",
            created["post"]["post_id"],
            "Requested filter",
            "Updated details",
            "request",
        )
        assert updated["post"]["category"] == "request"
        listed = backend.list_posts("reader")
        assert listed["categories"] == list(notice_board_backend.NOTICE_BOARD_CATEGORIES)
        assert listed["posts"][0]["category_label"] == "需求"

        with database().transaction() as conn:
            conn.execute("UPDATE posts SET category=NULL WHERE post_id=%s", (created["post"]["post_id"],))
        legacy = NoticeBoardBackend().list_posts("reader")["posts"][0]
        assert legacy["category"] == "other"
        assert legacy["category_label"] == "其他"
    with subtests.test(contract='test_notice_board_unread_state_tracks_new_posts_and_replies_per_user'), isolated_portal_case() as case_path:
        tmp_path = case_path
        backend = NoticeBoardBackend()
        created = backend.create_post("alice", "Status", "Initial post")
        post_id = created["post"]["post_id"]

        assert backend.list_posts("alice")["unread_count"] == 0
        bob_list = backend.list_posts("bob")
        assert bob_list["unread_count"] == 1
        assert bob_list["posts"][0]["unread"] is True
        assert bob_list["posts"][0]["unread_kind"] == "post"

        revision_one = bob_list["posts"][0]["notification_revision"]
        assert backend.mark_post_read("bob", post_id, revision_one)["unread"] is False
        backend.update_post("alice", post_id, "Edited status", "Edited body")
        assert backend.list_posts("BOB")["unread_count"] == 0

        first_reply = backend.add_reply("charlie", post_id, "First reply")
        revision_two = first_reply["post"]["notification_revision"]
        assert backend.list_posts("charlie")["unread_count"] == 0
        bob_after_reply = backend.list_posts("bob")
        assert bob_after_reply["unread_count"] == 1
        assert bob_after_reply["posts"][0]["unread_kind"] == "reply"

        backend.add_reply("alice", post_id, "Second reply")
        stale_mark = backend.mark_post_read("bob", post_id, revision_two)
        assert stale_mark["unread"] is True
        current_revision = stale_mark["notification_revision"]
        backend.mark_post_read("bob", post_id, current_revision)
        assert NoticeBoardBackend().list_posts("bob")["unread_count"] == 0
    with subtests.test(contract='test_notice_board_existing_history_becomes_the_unread_baseline'), isolated_portal_case() as case_path:
        tmp_path = case_path
        post_id = "notice_0123456789abcdef"
        with database().transaction() as conn:
            conn.execute("""INSERT INTO posts(post_id,title,content,author,created_at,updated_at,read_baseline)
                            VALUES (%s,'Existing post','Existing content','alice',
                                    '2026-08-01T10:00:00+08:00','2026-08-01T10:00:00+08:00',1)""", (post_id,))
        backend = NoticeBoardBackend()

        assert backend.list_posts("bob")["unread_count"] == 0
        backend.add_reply("alice", post_id, "A new reply")
        bob_list = backend.list_posts("bob")
        assert bob_list["unread_count"] == 1
        assert bob_list["posts"][0]["unread_kind"] == "reply"


def test_post_and_reply_changes_follow_the_permission_system(tmp_path: Path) -> None:
    """帖子修改与删除交由权限系统判定，回复只允许原作者删除

    回复删除按 PAR 授权。
    """
    backend = NoticeBoardBackend()
    created = backend.create_post("alice", "Owned post", "Body")
    post_id = created["post"]["post_id"]
    bob_reply = backend.add_reply("bob", post_id, "Bob reply")
    bob_reply_id = bob_reply["post"]["replies"][0]["reply_id"]
    alice_reply = backend.add_reply("alice", post_id, "Alice reply")
    alice_reply_id = alice_reply["post"]["replies"][1]["reply_id"]

    alice_detail = backend.get_post("alice", post_id)["post"]
    assert alice_detail["can_delete"] is True
    assert [reply["can_delete"] for reply in alice_detail["replies"]] == [
        True,
        True,
    ]
    assert backend.get_post("reader", post_id)["post"]["can_delete"] is True

    remaining = backend.delete_reply("alice", post_id, alice_reply_id)["post"]
    assert [reply["reply_id"] for reply in remaining["replies"]] == [bob_reply_id]
    backend.delete_reply("alice", post_id, bob_reply_id)
    deleted = backend.delete_post("bob", post_id)
    assert deleted == {"deleted": True, "post_id": post_id}
    assert backend.list_posts("reader")["post_count"] == 0


def test_stale_posts_fold_while_pinned_and_featured_posts_remain_visible(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """长期无活动的帖子被折叠，置顶和精选帖子保持展开，有新回复后取消折叠"""
    current = {"value": "2026-06-01T08:00:00+00:00"}
    monkeypatch.setattr(notice_board_backend, "_now_iso", lambda: current["value"])
    monkeypatch.setattr(
        notice_board_backend,
        "_now_datetime",
        lambda: datetime(2026, 8, 11, 8, 0, tzinfo=timezone.utc),
    )
    backend = NoticeBoardBackend(stale_after_days=30)

    old = backend.create_post("alice", "Old regular", "Body")
    current["value"] = "2026-06-02T08:00:00+00:00"
    featured = backend.create_post("bob", "Old featured", "Body")
    current["value"] = "2026-06-03T08:00:00+00:00"
    pinned = backend.create_post("charlie", "Old pinned", "Body")
    current["value"] = "2026-08-05T08:00:00+00:00"
    backend.create_post("dana", "Recent regular", "Body")
    current["value"] = "2026-08-11T08:00:00+00:00"

    assert backend.update_marks("alice", featured["post"]["post_id"], featured=True)["post"]["featured"]
    backend.update_marks("CASE-A", featured["post"]["post_id"], featured=True)
    backend.update_marks("tfi", pinned["post"]["post_id"], pinned=True)

    listed = backend.list_posts("reader")
    by_title = {post["title"]: post for post in listed["posts"]}
    assert [post["title"] for post in listed["posts"]] == [
        "Old pinned",
        "Old featured",
        "Recent regular",
        "Old regular",
    ]
    assert by_title["Old regular"]["folded"] is True
    assert by_title["Old featured"]["folded"] is False
    assert by_title["Old pinned"]["folded"] is False
    assert by_title["Recent regular"]["folded"] is False
    assert listed["folded_count"] == 1
    assert listed["featured_count"] == 1
    assert listed["stale_after_days"] == 30

    reloaded = NoticeBoardBackend(stale_after_days=30)
    assert reloaded.get_post("reader", featured["post"]["post_id"])["post"][
        "featured"
    ] is True

    backend.update_marks("CASE-A", featured["post"]["post_id"], featured=False)
    assert {
        post["title"]: post["folded"]
        for post in backend.list_posts("reader")["posts"]
    }["Old featured"] is True

    backend.add_reply("reader", old["post"]["post_id"], "Fresh reply")
    assert {
        post["title"]: post["folded"]
        for post in backend.list_posts("reader")["posts"]
    }["Old regular"] is False


def test_mark_post_unread_moves_the_read_position_back_one_revision(tmp_path: Path) -> None:
    """标记帖子未读时已读位置回退一个版本，再次标记已读后恢复"""
    backend = NoticeBoardBackend()
    post_id = backend.create_post("alice", "Status", "Body")["post"]["post_id"]
    backend.add_reply("alice", post_id, "Update")
    current = int(backend.get_post("bob", post_id)["post"]["notification_revision"])
    assert backend.mark_post_read("bob", post_id, current)["unread"] is False
    unread = backend.mark_post_unread("bob", post_id)
    assert unread == {"post_id": post_id, "read_revision": current - 1, "notification_revision": current, "unread": True}
    assert backend.mark_post_read("bob", post_id, current)["unread"] is False


def test_a_mention_alerts_mailbox_once_and_reading_the_post_on_home_reads_it(isolated_portal_case) -> None:
    """公告板 @ 在提及时写入被提及者的 Mailbox 行，在 Home 读完帖子即读到这条 @

    发帖、编辑新增和回复中的 @ 各提醒被提及者一次，作者自己和未被提及的人没有提醒；
    在 Home 只读到较早版本时 @ 保持未读，读完整个帖子后 Mailbox 中的 @ 也变为已读。

    :design: decision_15f7df737ed5
    """
    from management_portal.society_service.conversation import read_state as reads

    def unread(actor, post_id):
        return reads.row(reads.load(actor), notice_board_backend.mailbox_key(post_id))["unread"]

    with isolated_portal_case():
        backend = NoticeBoardBackend()
        post_id = backend.create_post("alice", "Status", "Body @bob @alice")["post"]["post_id"]
        assert unread("bob", post_id) and not unread("alice", post_id) and not unread("carol", post_id)
        first = int(backend.get_post("bob", post_id)["post"]["notification_revision"])
        backend.add_reply("alice", post_id, "@bob 再看一下")
        # Reading the earlier revision on Home leaves the newer mention unread.
        backend.mark_post_read("bob", post_id, first)
        assert unread("bob", post_id)
        current = int(backend.get_post("bob", post_id)["post"]["notification_revision"])
        backend.mark_post_read("bob", post_id, current)
        assert not unread("bob", post_id)
        backend.update_post("alice", post_id, "Status", "Body @bob @carol")
        assert unread("carol", post_id) and not unread("bob", post_id)


def test_get_post_instruction_reports_edit_and_delete_permissions(tmp_path: Path, monkeypatch) -> None:
    """GetPost 返回帖子的编辑和删除权限，作者与其他读者都可以编辑和删除"""
    from types import SimpleNamespace

    from management_portal.features.notice_board import web_isa as notice_board_web_isa

    backend = NoticeBoardBackend()
    post_id = backend.create_post("alice", "Plan", "body")["post"]["post_id"]
    monkeypatch.setattr(notice_board_web_isa, "_board", lambda: backend)

    def permissions(caller):
        return notice_board_web_isa.get_post(SimpleNamespace(caller=caller, argument={"post_id": post_id}.get))["permissions"]

    assert permissions("alice")["can_edit"] is True and permissions("alice")["can_delete"] is True
    assert permissions("reader")["can_edit"] is True and permissions("reader")["can_delete"] is True
    assert set(permissions("alice")) == {"can_edit", "can_delete"}


def test_post_patch_rejects_non_text_fields_without_overwriting_or_bumping_activity(monkeypatch):
    from types import SimpleNamespace

    from management_portal.features.notice_board import web_isa
    from management_portal.hatg.contracts import InstructionError

    board = NoticeBoardBackend()
    monkeypatch.setattr(web_isa, "_board", lambda: board)
    assert board.list_posts("alice")["posts"] == []
    original = board.create_post("alice", "Plan", "Keep this text")["post"]
    post_id = original["post_id"]

    def edit(changes):
        return web_isa.update_post(SimpleNamespace(
            caller="alice", argument={"post_id": post_id, "changes": changes}.get,
            expected_version_for=lambda _: original["notification_revision"],
        ))

    for changes in ({"title": "New", "content": None}, {"title": ["list"]}, {"category": None}):
        with pytest.raises(InstructionError):
            edit(changes)
        assert board.get_post("alice", post_id)["post"] == original
    updated = edit({"category": "bug"})["post"]
    assert (updated["category"], updated["title"], updated["content"]) == ("bug", "Plan", "Keep this text")


def test_post_instructions_compare_the_token_in_the_write_transaction(tmp_path: Path, monkeypatch) -> None:
    """帖子指令在写事务内比较通知修订号，令牌已被回复推进后，用旧令牌的标记、编辑、已读位置和删除都以 version_conflict 失败且不写入"""
    from types import SimpleNamespace

    from management_portal.features.notice_board import web_isa as notice_board_web_isa
    from management_portal.hatg.contracts import InstructionError

    backend = NoticeBoardBackend()
    post_id = backend.create_post("alice", "Plan", "body")["post"]["post_id"]
    monkeypatch.setattr(notice_board_web_isa, "_board", lambda: backend)
    stale = int(backend.get_post("alice", post_id)["post"]["notification_revision"])
    # Another caller replies after the token was read (and after the kernel's early check would have passed).
    backend.add_reply("bob", post_id, "a reply")
    current = int(backend.get_post("alice", post_id)["post"]["notification_revision"])
    assert current == stale + 1

    def call(handler, token, **arguments):
        inv = SimpleNamespace(caller="alice", argument={"post_id": post_id, **arguments}.get,
                              expected_version_for=lambda _object_id: token)
        return handler(inv)

    calls = {
        "UpdatePostMarks": (notice_board_web_isa.update_post_marks, {"pinned": True}),
        "UpdatePost": (notice_board_web_isa.update_post, {"changes": {"title": "Edited"}}),
        "SetPostUnread": (notice_board_web_isa.set_post_unread, {}),
        "UpdatePostReadVersion": (notice_board_web_isa.mark_post_read, {"notification_revision": stale}),
        "CreateReply": (notice_board_web_isa.create_reply, {"content": "late"}),
        "DeletePost": (notice_board_web_isa.delete_post, {}),
    }
    for name, (handler, arguments) in calls.items():
        with pytest.raises(InstructionError) as raised:
            call(handler, stale, **arguments)
        assert raised.value.code == "instruction.version_conflict", name
        assert raised.value.details == {"object_id": post_id, "expected_version": stale, "current_version": current}, name
    unchanged = backend.get_post("alice", post_id)["post"]
    assert unchanged["title"] == "Plan" and not unchanged.get("pinned") and unchanged["reply_count"] == 1

    # The current token passes; a second write that still holds the first token loses once the token moved.
    call(notice_board_web_isa.update_post_marks, current, pinned=True)
    assert backend.get_post("alice", post_id)["post"]["pinned"] is True
    call(notice_board_web_isa.create_reply, current, content="mine")
    with pytest.raises(InstructionError) as raised:
        call(notice_board_web_isa.create_reply, current, content="mine too")
    assert raised.value.details["current_version"] == current + 1


def test_summary_and_receipt_skip_bodies_and_edit_only_reads_the_target(monkeypatch):
    """Measure rows returned by Postgres, including reads hidden behind tool dispatch."""
    from types import SimpleNamespace

    from management_common.postgres.database import PostgresConnection
    from management_portal.features.notice_board import web_isa

    board = NoticeBoardBackend()
    monkeypatch.setattr(web_isa, "_board", lambda: board)
    target = board.create_post("alice", "One", "Keep me", "bug")["post"]["post_id"]
    board.add_reply("alice", target, "Target reply")
    other = board.create_post("alice", "Two", "Other")["post"]["post_id"]
    board.add_reply("alice", other, "Extra reply")
    with database().transaction() as conn:
        conn.execute("UPDATE posts SET category=NULL,notification_revision=NULL,mentions=NULL WHERE post_id=%s",
                     (other,))

    bodies = []
    execute = PostgresConnection.execute

    def measure(self, *args, **kwargs):
        result = execute(self, *args, **kwargs)
        fields = {column.name for column in result.description or ()}
        if "content" in fields and fields.intersection({"post_id", "reply_id"}):
            bodies.append(result.rowcount)
        return result

    monkeypatch.setattr(PostgresConnection, "execute", measure)
    inv = SimpleNamespace(caller="reader", argument={"post_id": target, "changes": {"title": "New"}}.get,
                          expected_version_for=lambda _id: 2)
    summaries = board.list_posts("reader")
    assert summaries["unread_count"] == 2
    assert all(row["reply_count"] == 1 and row["notification_revision"] == 2 for row in summaries["posts"])
    assert web_isa.version_of(inv, target) == 2
    assert web_isa.mark_post_read(inv) == {"read_revision": 2, "unread_count": 1}
    assert not bodies
    edited = web_isa.update_post(inv)["post"]
    assert (edited["title"], edited["category"], edited["content"]) == ("New", "bug", "Keep me")
    assert [reply["content"] for reply in edited["replies"]] == ["Target reply"]
    assert sum(bodies) == 2
    with database().database.snapshot() as conn:
        row = conn.execute("SELECT category,notification_revision,mentions FROM posts WHERE post_id=%s",
                           (other,)).fetchone()
        assert all(value is None for value in dict(row).values())


def test_deleted_reply_leaves_survivors_unchanged_and_append_keeps_floor_order():
    board = NoticeBoardBackend()
    post_id = board.create_post("alice", "Title", "Body")["post"]["post_id"]
    first, second, third = [board.add_reply("bob", post_id, text)["reply"]["reply_id"]
                            for text in ("one", "two", "three")]
    board.delete_reply("bob", post_id, second)
    fourth = board.add_reply("bob", post_id, "four")["reply"]["reply_id"]
    detail = board.get_post("bob", post_id)["post"]
    assert detail["notification_revision"] == 5
    assert [(r["reply_id"], r["floor"]) for r in detail["replies"]] == [(first, 1), (third, 2), (fourth, 3)]
    with database().database.snapshot() as conn:
        assert conn.execute("SELECT position FROM replies WHERE reply_id=%s", (third,)).fetchone()["position"] == 2


def test_reply_alert_failure_rolls_back_reply_revision_and_read_position(monkeypatch):
    board = NoticeBoardBackend()
    post_id = board.create_post("alice", "Title", "Body")["post"]["post_id"]

    def reject(*args):
        raise RuntimeError("alert unavailable")

    monkeypatch.setattr(board, "_alert_mentions", reject)
    with pytest.raises(RuntimeError, match="alert unavailable"):
        board.add_reply("bob", post_id, "@alice")
    assert board.get_post("bob", post_id)["post"]["replies"] == []
    assert board.revision("bob", post_id) == 1
    assert board.unread_count("bob") == 1


def test_mailbox_and_reply_receipt_do_not_transfer_post_or_reply_bodies(monkeypatch):
    from types import SimpleNamespace
    from management_common.postgres.database import PostgresConnection
    from management_portal.features.notice_board import web_isa

    board = NoticeBoardBackend()
    monkeypatch.setattr(web_isa, "_board", lambda: board)
    main = board.create_post("alice", "Target", "@Ann.lee please", "bug")["post"]["post_id"]
    legacy = board.create_post("alice", "Legacy", "@Ann.Lee", "request")["post"]["post_id"]
    other = board.create_post("alice", "Unrelated", "@Ann.lee.other", "bug")["post"]["post_id"]
    board.add_reply("someone", other, "x@ann.lee @@ann.lee @ann.lee+more")
    board.add_reply("someone", main, "@ann.lee question")
    with database().transaction() as conn:
        conn.execute("UPDATE posts SET mentions=NULL,notification_revision=NULL WHERE post_id=%s", (legacy,))
    execute = PostgresConnection.execute
    bodies = []

    def measure(self, *args, **kwargs):
        result = execute(self, *args, **kwargs)
        if "content" in {column.name for column in result.description or ()}:
            bodies.append(result.rowcount)
        return result

    monkeypatch.setattr(PostgresConnection, "execute", measure)
    inv = SimpleNamespace(caller="Charlie", argument={"post_id": main, "content": "@ANN.LEE last",
                                                    "category": "bug"}.get, expected_version_for=lambda _: 2)
    saved = web_isa.create_reply(inv)
    assert saved["notification_revision"] == 3 and set(saved) == {"reply", "notification_revision"}
    board.add_reply("Ann.Lee", main, "@Ann.Lee myself", include_post=False)
    board.add_reply("other", main, "@ss", include_post=False)
    board.add_reply("ß", main, "@SS", include_post=False)
    assert board.mention_events("ss")[0]["author"] == "other"
    events = {event["post_id"]: event for event in board.mention_events("Ann.Lee")}
    assert set(events) == {main, legacy}
    assert events[legacy]["context"] == "post"
    assert events[main]["event_id"].endswith(saved["reply"]["reply_id"])
    selected = web_isa.list_posts(inv)
    assert selected["post_count"] == 2
    assert selected["content_signature"] != board.list_posts("Charlie")["content_signature"]
    assert not bodies
