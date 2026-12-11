"""
:module: resource.service
"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from management_portal.resources import providers
from management_portal.resources.service import ResourceService


def test_provider_loading_is_lazy_atomic_and_recovers_per_type(monkeypatch, subtests):
    """资源解析和变更 provider 按类型懒加载，某类型注册失败不留残余且之后可重试（ResourceService 没有动作 provider）"""
    for capability, attr in [('resolver', '_resolvers'), ('mutation', '_mutation_providers')]:
        with subtests.test(capability=capability):
            attempts = []
            failing = True
            def install(service):
                attempts.append('device')
                if capability == 'resolver':
                    service.register_resolver('device', Mock())
                else:
                    service.register_mutation_provider(
                        'device', update=Mock(),
                        update_contract={'type': 'object', 'additionalProperties': False},
                    )
                if failing:
                    raise RuntimeError('isolated device registration failure')
            method = {'resolver': 'install_resolver', 'mutation': 'install_mutation_provider'}[capability]
            def module(name):
                if name.endswith('.device'):
                    return SimpleNamespace(**{method: install})
                return SimpleNamespace(**{method: lambda service: attempts.append('paper')})
            monkeypatch.setattr(providers, 'provider_plugins', lambda *args: (
                providers.ProviderPlugin('management_portal.resources.providers.device', {capability: frozenset({'device'})}),
                providers.ProviderPlugin('management_portal.features.paper.resource_provider', {capability: frozenset({'paper'})}),
            ))
            monkeypatch.setattr(providers, 'import_module', module)
            loader = providers.ProviderLoader(capability)
            keyword = {'resolver': 'resolver_loader', 'mutation': 'mutation_provider_loader'}[capability]
            service = ResourceService(**{keyword: loader})
            service._ensure_provider(capability, 'paper')
            assert attempts == ['paper']
            with pytest.raises(RuntimeError, match='isolated device'):
                service._ensure_provider(capability, 'device')
            registry = getattr(service, attr)
            assert 'device' not in registry.registered_types()
            service._ensure_provider(capability, 'paper')
            assert attempts == ['paper', 'device']
            failing = False
            service._ensure_provider(capability, 'device')
            service._ensure_provider(capability, 'device')
            assert attempts == ['paper', 'device', 'device']


def test_failed_domain_import_never_falls_back_to_index(monkeypatch):
    """领域 provider 导入失败时资源解析直接报错，不回退到索引"""
    loaded = []
    def module(name):
        loaded.append(name)
        raise ImportError('isolated domain import failure')
    monkeypatch.setattr(providers, 'import_module', module)
    service = ResourceService(resolver_loader=providers.install_resolvers)
    with pytest.raises(ImportError, match='isolated domain'):
        service.resolve('paper_0123456789ab')
    assert loaded == ['management_portal.features.paper.resource_provider']
    assert service._resolvers.registered_types() == frozenset()


def test_index_fallback_reserves_domain_owned_types():
    """索引兜底解析器只接管没有领域 provider 的资源类型"""
    index = Mock()
    index.indexed_types.return_value = {'paper', 'todo'}
    service = ResourceService(index_provider=index, resolver_loader=providers.install_resolvers)
    service.register_index_backed_resolver(Mock())
    assert service._resolvers.registered_types() == frozenset({'todo'})



def test_concurrent_cold_loads_publish_complete_provider_groups():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, current_thread, main_thread

    staged, release = Event(), Event()
    def install(service, kind):
        resolve = Mock()
        service.register_resolver(kind, resolve)
        if current_thread() is not main_thread():
            staged.set()
            assert release.wait(5)
        if kind == "device":
            service.register_resolver("repo", resolve)
            return {"device", "repo"}
        return {kind}

    service = ResourceService(resolver_loader=SimpleNamespace(for_type=install))
    with ThreadPoolExecutor(max_workers=1) as pool:
        loading = pool.submit(service._ensure_resolvers, "device")
        try:
            assert staged.wait(3)
            assert service._resolvers.registered_types() == set()
            service._ensure_resolvers("paper")
            service._ensure_resolvers("device")
            assert service._resolvers.registered_types() == {"device", "repo", "paper"}
            winner = service._resolvers.resolver_for("device")
            assert service._resolvers.resolver_for("repo").resolve is winner.resolve
        finally:
            release.set()
        loading.result(timeout=3)
    assert service._resolvers.resolver_for("device") is winner


def test_concurrent_dynamic_publication_merges_and_rolls_back_conflicting_batch():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    service = ResourceService()
    registry = service._resolvers
    for conflict in (False, True):
        staged, release = Event(), Event()
        def publish():
            with registry.transaction():
                service.register_resolver("paper", Mock(), replace=True)
                service.register_resolver("device" if conflict else "repo", Mock())
                staged.set()
                assert release.wait(5)
        with ThreadPoolExecutor(max_workers=1) as pool:
            installing = pool.submit(publish)
            try:
                assert staged.wait(3)
                old = registry.resolver_for("paper") if conflict else None
                service.register_resolver("device" if conflict else "report", Mock())
            finally:
                release.set()
            if conflict:
                with pytest.raises(ValueError, match="already registered"):
                    installing.result(timeout=3)
                assert registry.resolver_for("paper") is old
            else:
                installing.result(timeout=3)
                assert registry.registered_types() == {"paper", "repo", "report"}


def test_nested_registration_failure_and_retained_stage_cannot_change_published_types():
    service = ResourceService()
    registry = service._resolvers
    with registry.transaction() as stage:
        service.register_resolver("repo", Mock())
        with pytest.raises(ValueError, match="already registered"):
            with registry.transaction():
                service.register_resolver("device", Mock())
                service.register_resolver("repo", Mock())
    stage.entries.clear()
    assert registry.registered_types() == {"repo"}


def test_resource_read_keeps_authorized_resolver_during_replacement():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    address = "device_0123456789ab"
    authorized, release = Event(), Event()

    def authorize(record, *, actor):
        if actor != record["record"]["viewer"]:
            raise PermissionError("denied")
        if actor == "alice":
            authorized.set()
            assert release.wait(5)

    service = ResourceService(access_policy=SimpleNamespace(authorize_read=authorize))
    def install(viewer):
        service.register_resolver("device",
            lambda *args, **kwargs: {"record": {"resource_id": address, "viewer": viewer}},
            read_content=lambda resolved, **kwargs: (viewer.encode(), "text/plain", resolved),
            replace=True)
    install("alice")
    with ThreadPoolExecutor(max_workers=1) as pool:
        reading = pool.submit(service.read_content, address, actor="alice")
        try:
            assert authorized.wait(3)
            install("bob")
            with pytest.raises(PermissionError):
                service.read_content(address, actor="alice")
            assert service.read_content(address, actor="bob")[0] == b"bob"
        finally:
            release.set()
        assert reading.result(timeout=3)[0] == b"alice"
