"""
:module: workflow.wall
"""
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest


from management_portal.features.notice_board import backend as notice_board_backend; from management_portal.features.pulse import portal_pulse_backend
from management_portal.web import serve_management_portal as portal
from management_portal.web import http_overview


def _publications():
    """Every stored Pulse publication, read through the store's latest-first query."""
    with portal_pulse_backend.pulse_publication_store.database().read() as connection:
        return portal_pulse_backend.pulse_publication_store.latest_items(connection)


@pytest.fixture(autouse=True)
def daily_news_editions(monkeypatch):
    monkeypatch.setattr(http_overview, "daily_news_editions",
                        lambda: {"main": {"title": "Main", "lineage_id": "lineage_111111111111"}})

def test_daily_news_unreadable_today_does_not_fallback(tmp_path, monkeypatch):
    """当天日报文件不可读时返回错误，不回退到前一天的日报"""
    today = datetime.now().astimezone().date()
    current = tmp_path / f"{today.isoformat()}__daily_news.md"
    current.write_text("unreadable fixture")
    previous = tmp_path / f"{(today - timedelta(days=1)).isoformat()}__daily_news.md"
    previous.write_text("must not return this")
    monkeypatch.setattr(http_overview, "_daily_news_root", lambda _lineage_id: tmp_path)
    original = Path.read_text

    def read_text(path, *args, **kwargs):
        if path == current:
            raise PermissionError("offline unreadable fixture")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    result = http_overview._daily_news_payload()
    assert result["status"] == "error"
    assert result["content"] == ""
    assert result["path"] == str(current)
    assert "unreadable fixture" in result["error"]


def test_pulse_publication_owner_identity_and_idempotency(tmp_path, monkeypatch):
    """Pulse 发布以调用者为所有者且重复发布幂等，非法来源或他人条目被拒，只有所有者能撤回"""
    pulse = portal_pulse_backend
    summary = tmp_path / "daily.json"
    summary.write_text(json.dumps({
        "period": "daily", "key": "fixture",
        "content": {"user_private_updates": {
            "alice": {"items": [{"id": "one", "text": "Alice private item"}]},
            "bob": {"items": [{"id": "two", "text": "Bob private item"}]},
        }},
    }))
    monkeypatch.setattr(pulse, "_summary_path", lambda period, key: summary if key == "fixture" else tmp_path / "missing.json")
    monkeypatch.setattr(pulse, "get_home_payload", lambda actor: {"items": _publications()})
    payload = {"source_period": "daily", "source_key": "fixture", "item_id": "one", "owner": "bob"}
    first = pulse.update_publication("alice", payload)
    second = pulse.update_publication("alice", payload)
    assert len(second["items"]) == 1
    assert second["items"][0]["owner"] == "alice"
    assert second["items"][0]["publication_id"] == first["items"][0]["publication_id"]
    for patch in [{"source_period": "invalid"}, {"source_key": ""}, {"source_key": "missing"}, {"item_id": "two"}]:
        with pytest.raises((ValueError, PermissionError)):
            pulse.update_publication("alice", {**payload, **patch})
    # Retracting names the item; only its owner's publication is derived from it.
    item = {"action": "unpublish", "source_period": "daily", "source_key": "fixture", "item_id": "one"}
    with pytest.raises(PermissionError):
        pulse.update_publication("bob", item)
    assert len(_publications()) == 1
    assert pulse.update_publication("alice", item)["items"] == []


def test_notice_mention_read_cursor_and_failed_delivery_are_independent(tmp_path, monkeypatch):
    """@ 提及事件不因已读而消失，新回复产生新的提及事件，通知投递失败时帖子仍保存"""
    monkeypatch.setattr(notice_board_backend, "publish_projection_change", lambda *args, **kwargs: None)
    board = notice_board_backend.NoticeBoardBackend()
    post = board.create_post("alice", "Fixture", "Please inspect @bob")["post"]
    event = board.mention_events("bob")[0]
    board.get_post("bob", post["post_id"])
    board.mark_post_read("bob", post["post_id"], post["notification_revision"])
    assert board.mention_events("bob")[0]["event_id"] == event["event_id"]
    board.add_reply("charlie", post["post_id"], "Follow up @bob")
    assert board.mention_events("bob")[0]["context"] == "reply"
    assert board.mention_events("bob")[0]["event_id"] != event["event_id"]

    def reject(*args, **kwargs):
        raise RuntimeError("offline delivery failure")

    monkeypatch.setattr(notice_board_backend, "publish_projection_change", reject)
    with pytest.raises(RuntimeError, match="offline delivery failure"):
        board.create_post("alice", "Persisted despite notification failure", "@bob")
    posts = notice_board_backend.NoticeBoardBackend().list_posts("bob")["posts"]
    assert any(item["title"] == "Persisted despite notification failure" for item in posts)


def test_notice_backend_has_no_eight_image_post_limit(tmp_path, monkeypatch):
    """公告帖子可引用 9 张以上图片，内容原样保存"""
    monkeypatch.setattr(notice_board_backend, "publish_projection_change", lambda *args, **kwargs: None)
    board = notice_board_backend.NoticeBoardBackend()
    content = "\n".join(f"![fixture](/api/uploads/upload_{index:012x})" for index in range(9))
    post = board.create_post("alice", "Nine references", content)["post"]
    assert post["content"] == content
