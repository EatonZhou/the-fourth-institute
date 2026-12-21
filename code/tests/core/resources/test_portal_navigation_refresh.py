"""Native navigation remains usable while its readable catalog refreshes.

:module: workbench.shell
"""
from pathlib import Path
import os
import subprocess
import pytest

from management_portal.resources.portal import portal_route_script
from management_portal.web import frontend_manifest


@pytest.mark.parametrize("mode", ["interaction", "ordering", "secondary-pointer", "welcome"])
def test_navigation_hydration_preserves_click_and_keyboard_target(mode, tmp_path):
    """导航异步加载及恢复时保留点击、键盘焦点和当前账号的欢迎卡片关闭状态。

    :module: workbench.panels
    :design: decision_e486671af066
    :risk: no-external-side-effects
    :profiles: local.fixture
    """
    script = Path(__file__).resolve().parents[1] / "javascript/portal_nav_refresh.cjs"
    routes = tmp_path / "portal_resource_routes.js"
    routes.write_bytes(portal_route_script())
    shell = tmp_path / "shell.html"
    shell.write_bytes(frontend_manifest.inject(
        b'<!doctype html><html><head></head><body><nav data-portal-navigation data-portal-nav></nav>'
        b'<main>Destination</main></body></html>'
    ))
    result = subprocess.run(["node", str(script), mode], capture_output=True, text=True, timeout=60,
                            env={**os.environ, "PORTAL_TEST_RESOURCE_ROUTES": str(routes), "PORTAL_TEST_SHELL": str(shell)})
    assert result.returncode == 0, result.stdout + result.stderr
