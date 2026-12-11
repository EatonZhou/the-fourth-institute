"""Idle projections expire without another request or a manual cache clear.

:module: lineage.service
"""
import threading
import time
import weakref

from management_portal.society_service.lineage.read_cache import LineageReadCache


def test_idle_cache_releases_payload_and_timer_without_a_request():
    released = threading.Event()

    class Payload:
        def __del__(self):
            released.set()

    cache = LineageReadCache(ttl_seconds=0.03)
    cache.load('state', ('root', 'lineage', 'actor'), 1, lambda: {'payload': Payload()})
    assert released.wait(2), 'Expired payload remains strongly owned during idle'
    assert cache.diagnostics()['kinds']['state']['entries'] == 0


def test_expiry_worker_does_not_keep_discarded_cache_alive():
    cache = LineageReadCache(ttl_seconds=10)
    cache.load('view', ('root', 'lineage', 'actor'), 1, lambda: {'value': 1})
    released = threading.Event()
    owner = weakref.ref(cache, lambda _: released.set())
    del cache
    assert released.wait(2)
    assert owner() is None


def test_invalidated_builder_cannot_republish_over_new_version():
    from concurrent.futures import ThreadPoolExecutor

    cache = LineageReadCache(ttl_seconds=10)
    key = ('root', 'lineage', 'actor')
    started, release = threading.Event(), threading.Event()

    def build_old():
        started.set()
        assert release.wait(3)
        return {'version': 1}

    with ThreadPoolExecutor() as pool:
        old = pool.submit(cache.load, 'state', key, 1, build_old)
        try:
            assert started.wait(2)
            cache.invalidate('lineage')
            cache.load('state', key, 2, lambda: {'version': 2})
        finally:
            release.set()
        assert old.result() == {'version': 1}
    assert cache.get('state', key, 1) is None
    assert cache.get('state', key, 2) == {'version': 2}


def test_replacing_full_cache_does_not_evict_unrelated_actor():
    cache = LineageReadCache(ttl_seconds=10, max_entries=2)
    first, second = ('root', 'lineage', 'actor-a'), ('root', 'lineage', 'actor-b')
    try:
        cache.load('state', first, 1, lambda: {'fingerprint': 1})
        cache.load('state', second, 2, lambda: {'fingerprint': 2})
        cache.load('state', first, 3, lambda: {'fingerprint': 3})
        assert cache.get('state', second, 2) is not None
        assert cache.get('state', first, 1) is None
        assert cache.get('state', first, 3) is not None
    finally:
        cache.clear('state')


def test_concurrent_replacement_expiration_and_invalidation():
    cache = LineageReadCache(ttl_seconds=.005)
    errors = []

    def exercise(actor):
        key = ('root', 'lineage', actor)
        try:
            for version in range(40):
                cache.load('state', key, version, lambda: {'fingerprint': version})
                result = cache.get('state', key, version)
                assert result is None or result['fingerprint'] == version
                if version % 7 == 0:
                    cache.invalidate('lineage')
                time.sleep(.001)
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=exercise, args=(str(index),)) for index in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(3)
        assert not thread.is_alive()
    assert not errors
    deadline = time.monotonic() + 2
    while any(cache._records.values()) and time.monotonic() < deadline:
        time.sleep(.01)
    assert not any(cache._records.values())
