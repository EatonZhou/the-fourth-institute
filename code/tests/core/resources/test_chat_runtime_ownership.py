"""Standalone runtime/Harness capability and lifecycle behavior.

:module: workbench.chat
:importance: P2
"""
from pathlib import Path
import subprocess


def test_native_runtime_and_harness_ownership_in_browser():
    """原生模块独立宿主按能力展示控件，迟到读取及保存不能接管新面板或已销毁实例。

    Chromium 加载生产 ESM 与 UI 样式，使用受控服务返回。实际点击能力开关和运行设置，
    检查写入版本、幂等键、只读和不支持的功能；新编辑不被旧保存锁定，两个实例独立释放
    运行设置监听及重启订阅。此夹具不连接真实账号，也不调用真实 Session 重启。
    """
    result = subprocess.run(
        ['node', str(Path(__file__).resolve().parents[1] / 'javascript/chat_runtime_ownership.browser.cjs')],
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
