"""Society creation forms with isolated catalog responses.

:module: lineage.team
"""
import subprocess
from pathlib import Path


def test_first_team_project_and_account_choices():
    """首次建队时校验项目与可用账号，等待当前账号的模型目录并保留草稿。

    :design: decision_fd9851ae01c0
    """
    script = Path(__file__).with_name("javascript") / "lineage_first_team.browser.cjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
