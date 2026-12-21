"""Knowledge primary rename UI with isolated browser transport.

:module: workflow.knowledge
:importance: P1
"""
from pathlib import Path
import subprocess

from management_portal.resources.portal import portal_route_script


def test_knowledge_file_rename_browser():
    script = Path(__file__).with_name("javascript") / "knowledge_file_rename.browser.cjs"
    result = subprocess.run(
        ["node", str(script), "--workers=1"], input=portal_route_script().decode(), capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_knowledge_file_rename_reload_recovery():
    script = Path(__file__).with_name("javascript") / "knowledge_file_rename.browser.cjs"
    result = subprocess.run(
        ["node", str(script), "--workers=1", "--recovery-only"],
        input=portal_route_script().decode(), capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
