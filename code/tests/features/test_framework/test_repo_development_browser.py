"""Repo development uses real Workbench, editor, preview and Chat components.

:module: workflow.repository
"""
import json
from pathlib import Path
import subprocess

from management_portal.resources.portal import portal_route_script
from management_portal.features.test_framework.slots import acquire


def test_repo_development_browser():
    lease = acquire("browser", 1, stop=lambda: False)
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).resolve().parents[1] / "repo/javascript/repo_development.browser.cjs")],
            input=json.dumps({"routeScript": portal_route_script().decode()}),
            capture_output=True, text=True, timeout=120,
        )
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        lease.release()
