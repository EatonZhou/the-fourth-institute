"""Shared test fixtures for lineage program runtime integration."""

from __future__ import annotations
from tests.support import society_service_test_support as lineage_test_support
from tests.support.society_service_test_support import install_resource_boundary
import json
from pathlib import Path
import pytest
from management_portal.society_service.lineage import aggregate as lineage_aggregate
from tests.support.instance_test_support import lineage_folders


ACTOR = "sample_admin"


PRODUCER_A = "resident_aaaaaaaaaaaa"


WORK_A = "resident_dddddddddddd"


WORK_B = "resident_eeeeeeeeeeee"


def _packet_reply(prompt: str) -> str:
    """A Resident reply carrying one structured message Packet."""
    payload = {'key': 'default', 'priority': 0, 'message': {'text': prompt, 'data': {}}}
    return "<packet>" + json.dumps(payload, ensure_ascii=False) + "</packet>"


@pytest.fixture()
def runtime_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    from management_portal.society_service import execution_client

    # The fixture creates real Execution records in the disposable database.
    # Give Society that owner through its AgentData interface.
    monkeypatch.setattr(execution_client, "agent_data", get_agent_data_store())
    root = tmp_path / "lineages"
    monkeypatch.setattr(lineage_aggregate, "DATA_ROOT", root)
    lineage_folders(monkeypatch, root / "lineages")
    install_resource_boundary(monkeypatch)
    lineage_test_support.install_registered_lineage_members(monkeypatch)
    monkeypatch.setattr(
        lineage_test_support,
        "NODE_ACTIVE_JOB_RESOLVER",
        lambda _node, _actor: False,
    )
    monkeypatch.setattr(
        lineage_test_support,
        "LATEST_COMPLETED_MESSAGE_RESOLVER",
        lambda _resident_id, _actor: {},
    )
    monkeypatch.setattr(
        lineage_test_support,
        "RESIDENT_INPUT_STATE_RESOLVER",
        None,
    )
    return root


def _worker(resident_id: str) -> dict:
    return {
        "id": resident_id,
        "title": resident_id,
    }


def _component(
    component_id: str,
    kind: str,
    **config: str,
) -> dict:
    return {"id": component_id, "kind": kind, "config": config}


def _wire(
    wire_id: str,
    kind: str,
    source: str,
    target: str,
    *,
    config: dict | None = None,
) -> dict:
    wire = {
        "id": wire_id,
        "kind": kind,
        "source": source,
        "target": target,
    }
    if config is not None:
        wire["config"] = config
    return wire
