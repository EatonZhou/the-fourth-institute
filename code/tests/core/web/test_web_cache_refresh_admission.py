"""A denied background worker must not leave readers joined to a dead refresh.

:module: platform.core
"""

import pytest

from management_portal.web import web_read_caches


@pytest.mark.parametrize('mode', ['cold', 'stale'])
def test_failed_thread_start_releases_refresh_and_allows_next_read(monkeypatch, mode):
    cache = web_read_caches.ProjectionCache(30)
    old = {'revision': 1}
    if mode == 'stale':
        cache.get('viewer', lambda: old)
        cache.invalidate(preserve_stale=True)
    admitted = []

    def refuse(target, args):
        admitted.append(target)
        raise RuntimeError("worker unavailable")

    try:
        with monkeypatch.context() as patch:
            patch.setattr('management_portal.web.read_cache.start_new_thread', refuse)
            options = {'cold_value': {'loaded': False}} if mode == 'cold' else {}
            assert cache.get('viewer', lambda: pytest.fail('No worker was started'), **options) == (
                options['cold_value'] if mode == 'cold' else old)
        assert len(admitted) == 1
        assert not cache._slots["viewer"].current.building
        assert cache.get('viewer', lambda: {'revision': 2}, allow_stale=False) == {'revision': 2}
    finally:
        cache.invalidate()
