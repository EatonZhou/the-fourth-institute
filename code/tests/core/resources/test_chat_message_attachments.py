"""Sent-message attachments share one identity across body and media metadata.

:aspects: ui, behavior


:module: platform.core
"""
import json
from pathlib import Path
import subprocess

from management_portal.execution.message_projection import chat_text_projection
from management_portal.resources.portal import portal_route_script


def test_sent_attachment_identity_and_layout():
    source = Path(__file__).resolve().parents[1] / "javascript/chat_message_attachments.browser.cjs"
    path = "/share/Projects/AI员工/agents/lineage_0123456789ab/residents/resident_0123456789ab/workspace/work/article-library.html"
    marker = '\ue200visualize\ue202' + json.dumps({"path": path, "mode": "wide"}, indent=2, ensure_ascii=False) + '\ue201'
    parts = [{"type": "text", "text": "🌐 交互示意\n" + marker[:12]}, {"type": "text", "text": marker[12:]}]
    visual = {"message_id": "demo", "role": "agent", "content_parts": parts,
              "chat_text_projection_version": 2, "chat_text_projection": chat_text_projection(parts, "agent")}
    result = subprocess.run(
        ["node", str(source)], input=json.dumps({"routeScript": portal_route_script().decode(),
                                               "visual": visual, "visualPath": path}),
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
