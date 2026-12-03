"""Workbench Studio reconciles ambiguous delete receipts against its owner.

:module: workflow.studio
:feature: workbench
:importance: P1
"""
from pathlib import Path
import subprocess


def test_studio_delete_readback():
    script = Path(__file__).with_name("javascript") / "workbench_delete.browser.cjs"
    subprocess.run(["node", str(script)], check=True, timeout=60)
