"""The Resident sidebar of the lineage page through production JavaScript.

:module: lineage.service
"""
from pathlib import Path
import os
import sys
import subprocess


def test_sidebar_search_feedback_and_visit_lifetime():
    """搜索条件和匹配数可见，无结果能恢复；搜索不跨页面访问恢复。"""
    source = Path(__file__).with_name("javascript") / "sidebar_search_feedback.cjs"
    result = subprocess.run(
        ["node", "--experimental-vm-modules", "--test", str(source)], env={**os.environ, "TFI_TEST_PYTHON": sys.executable}, capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_navigation_slides_out_on_hover_until_pinned():
    """鼠标设备上导航栏默认收在活动轨，悬停视图图标滑出、离开收回；图钉固定后停靠。"""
    source = Path(__file__).with_name("javascript") / "lineage_navigation_flyout.cjs"
    result = subprocess.run(
        ["node", "--experimental-vm-modules", "--test", str(source)], env={**os.environ, "TFI_TEST_PYTHON": sys.executable}, capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_lineage_workbench_sidebar():
    """导航列表显示 Which Resident 和个人助手门面、跟随标题并在不可达时移除；缺少对话的 Project 不显示为无权限"""
    source = Path(__file__).with_name("javascript") / "lineage_workbench_sidebar.cjs"
    result = subprocess.run(
        ["node", "--experimental-vm-modules", "--test", str(source)], env={**os.environ, "TFI_TEST_PYTHON": sys.executable}, capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
