"""Recommendation choices use the shared send receipt and retain the selected source.

:module: platform.core
"""
import json
from pathlib import Path
import subprocess

from management_portal.resources.portal import portal_route_script


def test_handoff_selection_delivery():
    script = Path(__file__).with_name("javascript") / "chat_handoff_selection.cjs"
    result = subprocess.run(
        ["node", str(script)], input=json.dumps({"routeScript": portal_route_script().decode()}),
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
