"""Shared test fixtures for wall resident cleanup."""

from types import SimpleNamespace
import pytest
from management_portal.features.wall import residents as wall_residents


@pytest.fixture
def allocation(monkeypatch):
    roles, releases = {}, []
    def release(app, actor, selected, *, retain, preserve_paths):
        assert preserve_paths
        released = set(selected.values()) - retain
        releases.append((dict(selected), set(retain)))
        for name, rid in list(roles.items()):
            if selected.get(name) == rid and rid in released:
                del roles[name]
        return released
    app = {'bindings': {'main': {'residents': roles}}}
    service = SimpleNamespace(store=SimpleNamespace(builtin=lambda *_: app), release_roles=release)
    monkeypatch.setattr(wall_residents, 'get_service', lambda: service)
    return roles, releases, service
