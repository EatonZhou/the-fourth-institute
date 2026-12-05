"""Shared fixtures and builders for workspace resource rename."""

from tests.support.isa_test_support import installed_instruction_store

from types import SimpleNamespace
import pytest
from management_common.portal.database import portal_database
from management_portal import permission_system
from management_portal.hatg.contracts import InstructionCall, InstructionContext
from management_portal.hatg.kernel import InstructionKernel
from management_portal.resources import isa
from management_portal.resources.providers import install_mutation_providers, install_resolvers
from management_portal.resources.service import ResourceService
from management_portal.resources.workspace.store import get_workspace_store


WID = "workspace_123456789abc"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    store = get_workspace_store()
    store.ensure(WID, str(tmp_path), title="Before")
    # No discovery record is available: all identity reads must use the owner.
    index = SimpleNamespace(supports_type=lambda kind: True, type_counts=dict,
                            project_updated=lambda *args, **kwargs: None,
                            project_unregistered=lambda *args, **kwargs: None)
    service = ResourceService(index_provider=index, resolver_loader=install_resolvers,
                              mutation_provider_loader=install_mutation_providers)
    monkeypatch.setattr(service, "notify_source_changed", lambda **kw: {"targets": [], "finished": False})
    monkeypatch.setattr(isa, "_service", lambda: service)
    from tests.support.permission_test_support import install_domain_test_backend
    install_domain_test_backend(monkeypatch)
    kernel = InstructionKernel(isa.binding(), store=installed_instruction_store(portal_database(schema="rename_isa")))

    def call(instruction, arguments, *, actor="alice", **controls):
        return kernel.execute(InstructionCall.from_payload({
            "instruction": instruction, "arguments": arguments, **controls,
        }), InstructionContext(caller=actor, entry="web"))

    def resolve(actor="alice"):
        return call("ResolveResource", {"address": WID}, actor=actor).raise_for_error()["resource"]

    def update(changes, *, actor="alice", wid=WID, **controls):
        return call("UpdateResource", {"resource_id": wid, "changes": changes}, actor=actor, **controls)

    return SimpleNamespace(store=store, service=service, call=call, resolve=resolve, update=update, root=tmp_path)
