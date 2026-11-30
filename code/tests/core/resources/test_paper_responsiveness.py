"""Paper startup and idle Reader layout, without user data or model calls.

:module: workflow.paper
:design: decision_528bf9985705
:importance: P1
"""
from pathlib import Path
import os
import subprocess

import pytest
from management_portal.resources.portal import portal_route_script


@pytest.mark.parametrize(('script', 'browser'), [
    pytest.param('paper_reader_idle_layout.cjs', 'chromium', id='paper_reader_idle_layout.cjs'),
    pytest.param('paper_startup_responsiveness.cjs', 'chromium', id='paper_startup_responsiveness.cjs'),
    pytest.param('paper_startup_responsiveness.cjs', 'firefox', id='firefox-keyword-search'),
    pytest.param('paper_chat_title_responsiveness.cjs', 'chromium', id='paper_chat_title_responsiveness.cjs'),
])
def test_paper_responsiveness(script, browser, tmp_path):
    routes = tmp_path / 'portal_resource_routes.js'
    routes.write_bytes(portal_route_script())
    result = subprocess.run(['node', str(Path(__file__).resolve().parents[2] / "features/paper/javascript" / script)],
                            capture_output=True, text=True, timeout=60,
                            env={**os.environ, 'PORTAL_TEST_RESOURCE_ROUTES': str(routes), 'PAPER_TEST_BROWSER': browser})
    assert result.returncode == 0, result.stdout + result.stderr
