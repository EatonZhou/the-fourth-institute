"""Mailbox embeds the shared Chatroom with isolated browser data.

:module: platform.core
"""
import json
from pathlib import Path
import subprocess

from management_portal.resources.portal import portal_route_script
from management_portal.web.frontend_assets import catalog
from management_portal.web.frontend_manifest import manifest


def test_mailbox_chatroom_in_browser():
    """群聊内嵌、发送、返回位置与生命周期；无权及账号切换不泄漏内容。

    :module: resident.conversation
    :importance: P1
    :design: decision_15f7df737ed5
    """
    modules = manifest()["modules"]
    view_path = catalog().static(modules["chatroom"])
    assert view_path and view_path.is_file()
    result = subprocess.run(
        ["node", str(Path(__file__).resolve().parents[1] / "javascript/mailbox_chatroom.browser.cjs")],
        input=json.dumps({"routeScript": portal_route_script().decode(),
                          "featureModules": modules, "chatroomPath": str(view_path)}),
        capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
