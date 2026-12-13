"""Mailbox list refresh, detail binding and notification navigation.

:module: resident.conversation
"""
from pathlib import Path
import subprocess


def test_mailbox_list_detail_and_navigation():
    source = Path(__file__).with_name("javascript") / "mailbox_inboxperf.cjs"
    subprocess.run(["node", str(source)], check=True, timeout=20)
