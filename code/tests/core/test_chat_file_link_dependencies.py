"""Dynamic Chat dependencies and preview request behavior.

:module: platform.core
"""

from pathlib import Path
import subprocess


def test_dynamic_chat_waits_for_shared_file_links_and_preview_requests_match():
    """动态打开 Chat 前等待共享文件链接加载，文件链接与 Workspace 预览发出相同的文件读取指令

    Resident 菜单动态加载 Chat 时只请求一次 portal_file_links.js，加载完成前不打开组件；对含中文、空格和 ?#& 的本机路径，
    文件链接探测与预览元数据、内容读取向 ReadLinkedWorkspaceFile 传递完整路径，共享路径不授予写权限。

    :module: workbench.preview
    :design: decision_61e50306cc79
    """
    script = Path(__file__).with_name("javascript") / "chat_file_link_loader.cjs"
    result = subprocess.run(["node", "--experimental-vm-modules", "--test", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
