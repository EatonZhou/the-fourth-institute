"""Shared test fixtures for lineage backend."""

from __future__ import annotations
from tests.support import society_service_test_support as lineage_test_support
from tests.support.society_service_test_support import install_resource_boundary
from pathlib import Path
import pytest
from management_portal.society_service.lineage import aggregate as lineage_aggregate
from tests.support.execution_layer_test_support import bind_test_execution_owner
from tests.support.instance_test_support import lineage_folders


@pytest.fixture()
def lineage_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request) -> Path:
    root = tmp_path / "lineages"
    monkeypatch.setattr(lineage_aggregate, "DATA_ROOT", root)
    lineage_folders(monkeypatch, root / "lineages")
    install_resource_boundary(monkeypatch)
    bind_test_execution_owner(tmp_path, monkeypatch, request)
    monkeypatch.setattr(
        lineage_test_support,
        "RESIDENT_TARGET_RESOLVER",
        lambda resident_ids: {
            resident_id: {
                "resident_id": resident_id,
                "lineage_id": "",
            }
            for resident_id in resident_ids
        },
    )
    monkeypatch.setattr(
        lineage_test_support,
        "NODE_ACTIVE_JOB_RESOLVER",
        lambda _node, _actor: False,
    )
    return root


def sample_lineage_payload() -> dict:
    return {
        "title": "HATG 交互探索",
        "description": "验证人类主导的多 Agent 工作流",
        "nodes": [
            {
                "id": "resident_0123456789ab",
                "title": "研究 Agent",
                "x": 20,
                "y": 35,
            },
            {
                "id": "resident_222222222222",
                "title": "设计 Agent",
                "x": 70,
                "y": 55,
            },
        ],
        "edges": [
            {
                "id": "edge_handoff",
                "source": "resident_0123456789ab",
                "target": "resident_222222222222",
                "type": "handoff",
                "label": "研究结论交接",
                "contract": {
                    "artifacts": ["research/summary.md"],
                    "acceptance": "包含证据和未决问题",
                },
            }
        ],
        "leader_resident_id": "resident_0123456789ab",
    }
