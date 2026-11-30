"""Composer instance isolation through native browser modules.

:module: workbench.chat
:importance: P1
"""
import json
from pathlib import Path
import subprocess

from management_portal.resources.portal import portal_route_script


def test_native_composers_keep_edits_and_pending_menus_separate():
    result = subprocess.run(
        ['node', str(Path(__file__).resolve().parents[1] / 'javascript/chat_composer_instances.browser.cjs')],
        input=json.dumps({'routeScript': portal_route_script().decode()}),
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
