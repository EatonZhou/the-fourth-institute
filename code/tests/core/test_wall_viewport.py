"""WALL native-view geometry and action reachability in constrained host slots.

:module: workflow.wall
"""
from pathlib import Path
import subprocess


def test_wall_viewport_preserves_board_and_action_access():
    """WALL 窄屏与低高度布局

    :module: workflow.wall
    """
    script = Path(__file__).resolve().parents[1] / "features/wall/javascript/wall_viewport.cjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def test_wall_restored_overview_and_unavailable_project():
    """WALL 工程切换时区分无方向、目录异常和空工程，并标明任务结束时间。

    :module: workflow.wall
    """
    script = Path(__file__).resolve().parents[1] / "features/wall/javascript/wall_board.cjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
