from types import SimpleNamespace

from management_common.postgres_notifications import schema_payloads


def test_burst_starts_only_after_matching_wakeup():
    reads = []
    batches = iter([
        ["other:a", "invalid", "ours:"],
        ["ours:b"],
        ["ours:b", "other:c", "ours:d:e"],
    ])

    class Listener:
        def notifies(self, *, timeout, stop_after):
            reads.append((timeout, stop_after))
            for payload in next(batches):
                yield SimpleNamespace(payload=payload)

    listener = Listener()
    assert list(schema_payloads(listener, "ours", timeout=1, burst_seconds=.02)) == []
    assert reads == [(1, 1)]
    assert set(schema_payloads(listener, "ours", timeout=1, burst_seconds=.02)) == {"b", "d:e"}
    assert reads == [(1, 1), (1, 1), (.02, None)]
