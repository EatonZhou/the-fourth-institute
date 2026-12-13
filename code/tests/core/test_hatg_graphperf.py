"""Native HATG projection and drag regressions.

:module: lineage.hatg
"""
from pathlib import Path
import subprocess


def test_hatg_graphperf():
    """画布展开和选择复用可见图，拖动保留当前坐标和已排队的个人偏好快照。"""
    script = Path(__file__).with_name("javascript") / "hatg_graphperf.cjs"
    result = subprocess.run(["node", "--test", str(script)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
