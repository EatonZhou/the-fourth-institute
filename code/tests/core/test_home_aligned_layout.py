"""
:module: platform.core
"""
import os
from pathlib import Path
import subprocess
import sys


def test_home_aligned_layout_removes_agent_access(tmp_path):
    script = Path(__file__).with_name("javascript") / "home_aligned_layout.cjs"
    subprocess.run(
        ["node", str(script)],
        env={**os.environ, "TFI_TEST_PYTHON": sys.executable, "HOME_ALIGNED_EVIDENCE": str(tmp_path)},
        check=True,
        timeout=60,
    )
