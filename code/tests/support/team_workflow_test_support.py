"""Shared fixtures and builders for wall04 residual 20260919."""

from types import SimpleNamespace
import subprocess
import uuid
import pytest
from tests.support.isa_test_support import reset_kernels, run
from management_portal.society_service.lineage import resident_nodes as lineage_resident_nodes; from management_portal.society_service.resident import protocol as resident_protocol, record_domain as resident_record_domain
from tests.support.cross_owner_storage_test_support import ACTOR, owners


LOCAL_POPEN = subprocess.Popen


@pytest.fixture
def team(owners, monkeypatch):
    reset_kernels()
    target = lineage_resident_nodes.create_lineage_resident(owners.lineage_id, {
        "title": "Residual target", "backend": "codex", "mode": "new_session",
    }, ACTOR)["resident"]
    resident_protocol.change_resident_state(
        target["resident_id"], ACTOR, state_domain="intake", transition="close",
    )
    target = resident_record_domain.find_resident(target["resident_id"])
    yield SimpleNamespace(owners=owners, source=owners.record, target=target, lineage_id=owners.lineage_id)
    reset_kernels()


def instruction(team, name, arguments, *, key=None, actor=ACTOR):
    return run(name, arguments, actor=actor, key=key or "residual-" + uuid.uuid4().hex)
