"""测试名额取得与释放异常时归还全部会话锁。

:module: operations.test-framework
:design: decision_8273271b67b1
:risk: no-external-side-effects
"""
from contextlib import contextmanager

import pytest

from management_portal.features.test_framework import slots


@pytest.mark.parametrize("failure", ["global", "pytest", "interrupt", "release"])
def test_partial_slot_failure_releases_every_lease(monkeypatch, failure):
    """先前名额和当前配对全部回收，保留原错误，释放幂等。"""
    monkeypatch.setattr(slots, "max_concurrency", lambda: 2)
    attempt = slots._try_slot

    @contextmanager
    def injected(kind, index):
        if index == 1 and kind == failure:
            raise OSError("slot failure")
        if index == 1 and failure == "interrupt":
            raise KeyboardInterrupt("slot failure")
        with attempt(kind, index) as held:
            yield held
            if held and failure == "release" and index == 1 and kind == "pytest":
                raise OSError("slot failure")

    monkeypatch.setattr(slots, "_try_slot", injected)
    with pytest.raises(KeyboardInterrupt if failure == "interrupt" else OSError, match="slot failure"):
        lease = slots.acquire("pytest", 2, stop=lambda: True)
        lease.release()
    if failure == "release":
        assert lease.count == 0
        lease.release()
    monkeypatch.setattr(slots, "_try_slot", attempt)
    retry = slots.acquire("pytest", 2, stop=lambda: True)
    assert retry and retry.count == 2
    retry.release()
