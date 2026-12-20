"""Native navigation remains usable while its readable catalog refreshes.

:module: workbench.shell
"""
from pathlib import Path
import os
import subprocess
import pytest

from management_portal.resources.portal import portal_route_script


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
    result = subprocess.run(["node", str(script), mode], capture_output=True, text=True, timeout=60,
                            env={**os.environ, "PORTAL_TEST_RESOURCE_ROUTES": str(routes)})
    assert result.returncode == 0, result.stdout + result.stderr
