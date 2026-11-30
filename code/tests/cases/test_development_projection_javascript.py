"""开发工作台的 Node 模型契约和 Chromium 交互场景。

:module: workbench.panels
"""
import os
from pathlib import Path
import subprocess
import sys

import pytest


APP = Path(__file__).resolve().parents[2] / "management_portal/workbench_projections/development_app"
SUITE = APP / "tests"
# Standalone Node suites predating the .test.mjs naming convention.
EXTRA = {
    "test_tfi_projection_format_compatibility_evolution.mjs",
    "test_tfi_projection_format_compatibility_evolution_loading.mjs",
    "test_tfi_projection_format_compatibility_progress.mjs",
    "test_tfi_projection_format_compatibility_shared.mjs",
    "test_tfi_projection_format_producers.mjs",
}
ESBUILD = {
    "architecture-protocol-workbench.test.mjs",
    "architecture-renderer-ownership.test.mjs",
    "instruction-workbench-renderer-d066.test.mjs",
    "test_tfi_projection_format_compatibility_evolution_loading.mjs",
}
PYTHON = {"architecture-provider-typed-example.test.mjs", "instruction-workbench.test.mjs"}


def run_node(files):
    subprocess.run(["node", "tests/run.mjs", "--test-concurrency=2", *sorted(files)],
                   cwd=APP, check=True, timeout=240,
                   env={**os.environ, "PROJECTION_TEST_PYTHON": sys.executable})


def test_node_contracts():
    """Node 执行模型、投影格式与冻结夹具断言。"""
    files = {p.name for p in SUITE.glob("*.test.mjs")} | EXTRA
    run_node(files - ESBUILD - PYTHON)


@pytest.mark.parametrize("files", [ESBUILD, PYTHON], ids=["esbuild", "python3"])
def test_native_tool_contracts(files):
    """分别用真实 esbuild 打包、Python 解释器验证教学样例。"""
    run_node(files)


@pytest.mark.parametrize("script", sorted(p.name for p in SUITE.glob("*.browser.mjs")))
def test_chromium_contract(script, tmp_path):
    """Playwright 驱动无头 Chromium，esbuild 编译真实组件，SDK 由场景夹具提供。"""
    subprocess.run(["node", str(SUITE / script)], cwd=APP, check=True, timeout=180,
                   env={**os.environ, "PROGRESS_SYNC_EVIDENCE": str(tmp_path),
                        "PACKAGING_SCREENSHOT": str(tmp_path / "packaging.png")})
