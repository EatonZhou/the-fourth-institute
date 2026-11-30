"""Shared Mailbox, To Do and personal assistant docking with isolated browser inputs.

:module: resident.conversation
:aspects: ui, behavior
:design: decision_15f7df737ed5
"""
from pathlib import Path
import os
import subprocess

import pytest


@pytest.mark.parametrize("case", ["standard", "glass-hover", "drag-performance"])
def test_shared_inbox_edge_docking(case):
    """Three entries dock together; independent To Do retains editing and mobile access.

    :risk: no-external-side-effects
    :profiles: local.fixture
    """
    code = Path(__file__).resolve().parents[2]
    runtime = code / "management_portal/features/test_framework/tau_runtime/node_modules/playwright"
    if not runtime.is_dir():
        pytest.skip("Optional browser runtime unavailable")
    result = subprocess.run(
        ["node", str(Path(__file__).with_name("javascript") / "agent_inbox_docking.cjs")],
        capture_output=True, text=True, timeout=90,
        env={**os.environ, "DOCKING_CASE": case},
    )
    assert result.returncode == 0, result.stdout + result.stderr
