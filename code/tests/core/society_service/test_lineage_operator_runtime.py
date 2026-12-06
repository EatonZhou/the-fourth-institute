"""Runtime checkpoints belong to executable Program components in the port model.

:module: operations.runtime
"""

from concurrent.futures import ThreadPoolExecutor
from management_portal.society_service.lineage import program_runtime
from tests.support.lineage_program_runtime_claims_test_support import lineage_id

COMPONENT = "filter_aaaaaaaaaaaa"

def test_component_runtime_checkpoint_is_read_back_from_authoritative_store(lineage_id):
    with program_runtime.component_state_transaction(lineage_id, COMPONENT) as state:
        state.update({"paused": True, "generation": 3})
    assert program_runtime.read_component_state(lineage_id, COMPONENT) == {"paused": True, "generation": 3}

def test_concurrent_component_runtime_updates_do_not_lose_checkpoints(lineage_id):
    def write(index):
        with program_runtime.component_state_transaction(lineage_id, COMPONENT) as state:
            state[str(index)] = index
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(write, range(18)))
    state = program_runtime.read_component_state(lineage_id, COMPONENT)
    assert {str(i): i for i in range(18)} == state

def test_deleting_component_state_does_not_create_operator_compatibility_state(lineage_id):
    with program_runtime.component_state_transaction(lineage_id, COMPONENT) as state:
        state["cursor"] = "event_1"
    with program_runtime.component_state_transaction(lineage_id, COMPONENT) as state:
        state.clear()
    assert program_runtime.read_component_state(lineage_id, COMPONENT) == {}
