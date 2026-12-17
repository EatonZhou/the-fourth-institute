""":module: execution.persistence"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
from unittest import mock

import pytest

from management_portal.execution.usage.token_usage_snapshot_cache import UsageSnapshots
from management_portal.runtime.status_cache_store import PublishedSnapshots
from scripts import retire_agent_status_cache as retire


def entry(version, status="ok", **fields):
    return {"payload": {"status": status, "snapshot_version": version}, **fields}


def test_late_writer_and_failure_cannot_hide_fresh_complete_or_partial_usage():
    """新版本部分统计可以替代完整统计。迟到的写入不能覆盖已发布的版本。"""
    cache = UsageSnapshots()
    key = "token_usage:v13:dev:alice"
    cache.publish(key, entry(10, last_forced_at=100))
    for candidate in (entry(9, "partial"), entry(11, "loading")):
        assert cache.publish(key, candidate)["payload"] == entry(10)["payload"]
    cache.publish(key, entry(12, "partial"))
    cache.publish(key, entry(13, "error"))
    assert cache.read(key)["payload"] == entry(12, "partial")["payload"]
    assert cache.read(key)["last_forced_at"] == 100
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda v: cache.publish(key, entry(v)), reversed(range(13, 100))))
    assert cache.read(key)["payload"]["snapshot_version"] == 99


def test_usage_isolation_eviction_and_restart_do_not_use_files():
    """实例、用户、契约分开读取。淘汰或重启后按需重建。"""
    cache = UsageSnapshots(limit=2)
    key = "token_usage:v13:dev:alice"
    with mock.patch.object(Path, "open", side_effect=AssertionError("disk access")):
        cache.publish(key, entry(1))
        assert cache.read(key)["payload"]["snapshot_version"] == 1
        for other in ("token_usage:v13:dev:bob", "token_usage:v13:release:alice", "token_usage:v12:dev:alice"):
            assert cache.read(other) == {}
        assert UsageSnapshots().read(key) == {}
        cache.publish("token_usage:v13:dev:bob", entry(2))
        cache.publish("token_usage:v13:release:alice", entry(3))
        assert cache.read(key) == {}


def test_published_status_keeps_previous_generation_after_failed_merge():
    """发布失败不改变当前快照或淘汰顺序。"""
    status = PublishedSnapshots(limit=2)
    status.update("one", lambda _: entry(1))
    status.update("two", lambda _: entry(2))
    with pytest.raises(RuntimeError):
        status.update("one", mock.Mock(side_effect=RuntimeError))
    assert status.read("one") == entry(1)
    status.update("three", lambda _: entry(3))
    assert status.read("one") == {}
    assert status.read("two") == entry(2)


def test_retire_only_disposable_snapshots_and_their_registrations(tmp_path, monkeypatch):
    """只读预检、在线写入保护、未知内容拒绝、清理与重入。"""
    from management_common.file.lock import lock_stream
    from management_common.file.retention import cache_file

    monkeypatch.setattr(retire, "portal_path", lambda _: tmp_path)
    root = tmp_path / "agent_status"
    usage = root / "status_cache.usage"
    usage.mkdir(parents=True)
    status = root / "status_cache.json"
    with cache_file(status, group="status"):
        status.write_text('{"disk_status:v3:one":{}}')
    lock = root / "status_cache.json.lock"
    lock.touch()
    sample = usage / (sha256(b"token_usage:dev:alice").hexdigest() + ".json")
    sample.write_text(json.dumps({"format": "usage-dictionary-v1", "key": "token_usage:v13:dev:alice"}))
    assert retire.retire() == dict(files=3, bytes=status.stat().st_size + sample.stat().st_size,
                                    registrations=1, apply=False)
    with lock.open("r+b") as handle, lock_stream(handle):
        with pytest.raises(RuntimeError, match="writer"):
            retire.retire(apply=True)
    unknown = root / "foreign"
    unknown.write_text("not a cache")
    with pytest.raises(ValueError, match="Unexpected"):
        retire.retire(apply=True)
    assert status.exists() and unknown.read_text() == "not a cache"
    unknown.unlink()
    sample.write_text("{}")
    with pytest.raises(ValueError, match="Unrecognized"):
        retire.retire(apply=True)
    sample.write_text(json.dumps({"format": "usage-dictionary-v1", "key": "token_usage:v13:dev:alice"}))
    assert retire.retire(apply=True)["files"] == 3
    assert not root.exists()
    assert retire.retire(apply=True) == dict(files=0, bytes=0, registrations=0, apply=True)
