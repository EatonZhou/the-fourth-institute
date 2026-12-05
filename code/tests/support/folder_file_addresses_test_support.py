"""Shared test fixtures for folder file addresses."""

import copy
from types import SimpleNamespace
from unittest import mock
import pytest
from management_portal.resources import ResourceService
from management_portal.resources import isa as resource_isa
from management_portal.resources.collaboration_registry import CollaborationDescriptorStore
from management_portal.resources.providers import install_resolvers
from management_portal.resources.registration import ResourceRegistrationStore
from tests.support.instance_test_support import lineage_folders


LINEAGE = "lineage_0123456789ab"


RESIDENT = "resident_0123456789ab"


@pytest.fixture
def folders(tmp_path, monkeypatch):
    # The Lineage entry under the Lineage root links to its Project folder, as in production.
    real = tmp_path / "project" / LINEAGE
    resident = real / "residents" / RESIDENT
    (resident / "notes").mkdir(parents=True)
    (resident / "resident.md").write_text("# Resident\n", encoding="utf-8")
    (resident / "notes" / "plan.md").write_text("plan", encoding="utf-8")
    (resident / ".claude").mkdir()
    (resident / ".claude" / "session.json").write_text("{}", encoding="utf-8")
    (resident / "secrets").mkdir()
    (resident / "secrets" / "key.txt").write_text("never listed", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside the folder", encoding="utf-8")
    (resident / "escape.md").symlink_to(outside)
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / LINEAGE).symlink_to(real, target_is_directory=True)
    lineage_folders(monkeypatch, agents)
    records = {
        RESIDENT: {"resource_id": RESIDENT, "resource_type": "resident", "title": "Resident", "source": {},
                   "facets": ["resident", "collaboration"], "url": "/lineage?resident=" + RESIDENT,
                   "attributes": {"status": "active", "relations": [{"kind": "lineage", "target_id": LINEAGE}]}},
        LINEAGE: {"resource_id": LINEAGE, "resource_type": "lineage", "title": "Lineage", "source": {},
                  "facets": ["lineage", "collaboration"], "url": "/lineage?lineage=" + LINEAGE,
                  "attributes": {"status": "active"}},
    }
    index = mock.Mock()
    index.indexed_types.return_value = frozenset({"resident", "lineage"})
    index.has_indexed_type.side_effect = lambda kind: kind in {"resident", "lineage"}
    index.get_resource.side_effect = lambda resource_id, *_args, **_kwargs: copy.deepcopy(records[resource_id])
    service = ResourceService(
        index_provider=index, collaboration_store=CollaborationDescriptorStore(),
        registration_store=ResourceRegistrationStore(), resolver_loader=install_resolvers,
    )
    from management_portal import permission_system

    from tests.support.permission_test_support import install_domain_test_backend
    install_domain_test_backend(monkeypatch)
    monkeypatch.setattr(resource_isa, "_service", lambda: service)
    return SimpleNamespace(service=service, resident=resident, real=real)


def read(address, **arguments):
    """ReadResource as alice."""
    return resource_isa.read_resource(SimpleNamespace(
        argument={"address": address, **arguments}.get, caller="alice", name="ReadResource"))
