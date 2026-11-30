"""
:module: platform.core
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from tests.support.runtime_configuration_support import BIND_CHILD_DATABASE, child_database_environment


ROOT = Path(__file__).resolve().parents[2]



def test_portal_entrypoint_uses_package_import() -> None:
    """Portal 入口模块可按 management_portal 包路径导入"""
    result = subprocess.run(
        [sys.executable, "-c", BIND_CHILD_DATABASE + 'import management_portal.web.serve_management_portal'],
        cwd=ROOT,
        env=child_database_environment(),
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
