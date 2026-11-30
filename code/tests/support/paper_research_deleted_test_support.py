"""Shared test fixtures for paper research deleted."""

import tempfile
import pytest
from tests.support.cross_owner_storage_test_support import owners, ACTOR
from tests.support.reader_ai_owner_chain_test_support import bind_paper
from management_portal.features.paper import chat_research as research; from management_portal.web import portal_ui_state, personal_ama
from management_portal.society_service import get_society_service


def prepare(owners, monkeypatch):
    from management_portal.resources.server import ResourceServiceServer
    from management_portal.society_service import resource_client
    # The cross-owner fixture runs in process. Preserve the server's verified
    # Society identity at this transport seam, as the real RPC dispatcher does.
    dispatcher = object.__new__(ResourceServiceServer)
    dispatcher.service = owners.resource
    class SocietyProjectionClient:
        def __getattr__(self, name):
            return getattr(owners.resource, name)

        def sync_collaboration_resources(self, resources):
            return dispatcher.dispatch('resource.collaboration.sync-many',
                                       {'resources': list(resources)}, actor='society-service')
    client = SocietyProjectionClient()
    monkeypatch.setattr(resource_client, 'get_resource_service', lambda: client)
    # An ordinary User or a self-reported actor never receives domain trust.
    with pytest.raises(PermissionError, match='authenticated SocietyService'):
        dispatcher.dispatch('resource.collaboration.sync-many', {'resources': []}, actor=ACTOR)
    with pytest.raises(ValueError, match='transport'):
        dispatcher.dispatch('resource.collaboration.sync-many',
                            {'resources': [], 'actor': 'society-service'}, actor=ACTOR)
    monkeypatch.setattr(tempfile,'tempdir',str(owners.root))
    monkeypatch.setattr(portal_ui_state.get_portal_ui_state_store(),'key_lock_root',owners.root/'ui-locks')
    native=bind_paper(owners,monkeypatch)
    personal=get_society_service().lineage.ensure_personal_ama(ACTOR,ACTOR)
    portal_ui_state.get_portal_ui_state_store().put(ACTOR,personal_ama.NAMESPACE,personal_ama.KEY,personal)
    def slot(name):
        value=research.reserve_slot(actor=ACTOR,operation_id=name,title=name)
        return research.provision_slot(actor=ACTOR,slot_id=value['slot_id'])
    return native,slot
