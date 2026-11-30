"""最小生成回放的 Lenia HTTP 兼容与真实构建资源完整性。

:module: operations.deployment
:design: decision_d88306d0bd17
:profiles: local.fixture
:risk: no-external-side-effects
"""
from pathlib import Path
import shutil
import subprocess

from tests.cases.fixtures.lenia_application import build_replay


def test_lenia_http_hashing_and_published_artifacts(tmp_path, monkeypatch):
    """无 WebCrypto 时校验有效与损坏帧，并核对真实构建应用包的全部资源。"""
    node = shutil.which("node")
    assert node is not None, "此测试需要 Node.js"
    public, artifacts, receipt = build_replay(tmp_path, monkeypatch)
    source = Path(__file__).with_name("javascript") / "lenia_http.mjs"
    result = subprocess.run(
        [node, str(source), str(public), str(artifacts), str(receipt)], capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
