"""Independent DOM contract for stable ID test_0d78eceb488e.

:module: workbench.panels
"""
from pathlib import Path
import subprocess


def test_resize_interruption_releases_pointer_and_selection():
    source = Path(__file__).with_name("javascript") / "workbench_resize_lifecycle.cjs"
    result = subprocess.run(
        ["node", "--test", str(source)], capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_nested_splits_fill_available_space():
    """折叠侧栏后的嵌套分栏填满可用空间，并保持拖动、展开和恢复比例。

    :risk: no-external-side-effects
    :profiles: local.fixture
    """
    source = Path(__file__).with_name("javascript") / "workbench_split_fill.browser.cjs"
    result = subprocess.run(
        ["node", str(source)], capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_fixed_collapsed_sibling_selection():
    """固定折叠面板组拒绝同组内容切换

    完整生产Workbench控制器和渲染在jsdom中执行，验证实际select禁用、focus/show拒绝及change不能绕过折叠约束；真实布局、焦点及物理输入仍由浏览器覆盖。

    :risk: no-external-side-effects
    :profiles: local.fixture
    """
    source = Path(__file__).with_name("javascript") / "workbench_visibility_state.cjs"
    result = subprocess.run(
        ["node", str(source), "fixed-collapsed"],
        capture_output=True, text=True, timeout=30,
    )
    print(result.stdout, end="")
    assert result.returncode == 0, result.stdout + result.stderr


def test_rail_restored_panel_collapses_to_nothing():
    """由活动轨恢复的面板折叠后不留折叠条，普通面板仍保留折叠条

    :risk: no-external-side-effects
    :profiles: local.fixture
    """
    source = Path(__file__).with_name("javascript") / "workbench_collapse_to_rail.cjs"
    result = subprocess.run(
        ["node", "--test", str(source)], capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_workbench_controls_in_browser():
    """工作台键盘切换与焦点、分栏手势中断、窄容器布局菜单及移动面板操作。

    :risk: no-external-side-effects
    :profiles: local.fixture
    """
    from management_portal.features.test_framework import slots
    source = Path(__file__).with_name("javascript") / "workbench_controls.browser.cjs"
    lease = slots.acquire('browser', 1, stop=lambda: False)
    try:
        result = subprocess.run(
            ["node", str(source)], capture_output=True, text=True, timeout=90,
        )
        print(result.stdout, end="")
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        lease.release()
