"""Authored report navigation and historical resource compatibility.

:design: decision_e3ced6d30f6b


:module: workflow.repository
"""
from pathlib import Path
import subprocess
import os
import pytest
from management_portal.web.frontend_manifest import manifest


@pytest.mark.parametrize('script', ['home_report_persistence.cjs','home_report_direct.cjs','home_report_quality.browser.cjs','home_dialogue_actions.browser.cjs'])
def test_report_navigation_only_reads_registered_reports(script):
    root=Path(__file__).resolve().parents[2]
    env = dict(os.environ, REPORT_MODULE=manifest()["modules"]["report"])
    subprocess.run(['node',str(root / "tests" / ("core/javascript" if script == "home_dialogue_actions.browser.cjs" else "features/home_report/javascript") / script)],cwd=root,env=env,check=True,timeout=100)
