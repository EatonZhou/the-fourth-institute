"""Shared test fixtures for society workspace move scope."""

import pytest
from management_portal.resources.workspace.store import get_workspace_store
from management_portal.society_service import state_store
from management_portal.society_service import workspace_dependencies as deps
from tests.support.resident_registration_resource_ack_test_support import registration  # noqa: F401


MOVING = 'workspace_aaaabbbbcccc'


OTHER = 'workspace_ddddeeeeffff'


OP = 'directory-move_scope_test'


@pytest.fixture
def setup(registration, tmp_path):
    resident, _ = registration
    store = get_workspace_store()
    store.ensure(MOVING, str(tmp_path / 'moving'))
    store.ensure(OTHER, str(tmp_path / 'outside'))
    return state_store.get_lineage_data_store().database, resident['resident_id']


def prepare(db, ids=(MOVING,)):
    with db.transaction() as conn:
        return deps.prepare_workspace_move_scope(OP, ids, connection=conn)
