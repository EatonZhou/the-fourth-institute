"""Mailbox 队首操作和旧暂存入口移除的浏览器回归测试。

:module: resident.conversation
:design: decision_15f7df737ed5
:importance: P1
"""
from pathlib import Path
import subprocess


def test_mailbox_hold_and_move_first_controls():
    """验证队首操作、权限、并发错误及聊天入口，并确认旧暂存控件不可用。"""
    script = Path(__file__).with_name("javascript") / "mailbox_hold_controls.browser.cjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    print(result.stdout, end="")
    assert result.returncode == 0, result.stdout + result.stderr
