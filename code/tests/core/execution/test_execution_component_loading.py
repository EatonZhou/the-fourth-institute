"""Execution components can be loaded in a worker or tool without bootstrapping the server."""
import json
from pathlib import Path
import subprocess
import sys

import pytest


ENTRY_POINTS = (
    "accounts.registrations", "agent_data.data_store", "harness.core",
    "providers.catalog", "scheduler.service", "service_client",
)


@pytest.mark.parametrize("entry", ENTRY_POINTS)
def test_component_does_not_load_other_implementations(entry):
    # The pytest process may already have initialized the entire control plane.
    probe = """
import importlib
import json
import sys

prefix = "management_portal.execution."
importlib.import_module(prefix + sys.argv[1])
print(json.dumps(sorted(name for name in sys.argv[2:] if prefix + name in sys.modules)))
"""
    completed = subprocess.run(
        [sys.executable, "-c", probe, entry, *ENTRY_POINTS, "accounts.adapters", "providers.updates", "service", "isa"],
        cwd=Path(__file__).resolve().parents[3], capture_output=True, text=True, check=True,
    )
    assert json.loads(completed.stdout) == [entry]
