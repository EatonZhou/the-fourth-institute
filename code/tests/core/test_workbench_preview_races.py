"""Studio preview replacement and cancellation before host mounting.

:module: workbench.panels
:importance: P1
"""
from pathlib import Path
import subprocess

import pytest


@pytest.mark.parametrize("boundary", ["studio", "host", "region"])
def test_workbench_preview_races(boundary):
    script = Path(__file__).with_name("javascript") / "workbench_preview_races.cjs"
    result = subprocess.run(
        ["node", "--test", f"--test-name-pattern=^{boundary} ", str(script)],
        capture_output=True, text=True, timeout=30,
    )
    print(result.stdout, end="")
    assert result.returncode == 0, result.stdout + result.stderr


def test_workspace_and_lineage_preview_initial_line():
    script = Path(__file__).with_name("javascript") / "preview_initial_line.browser.cjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def test_manual_preview_refresh_and_large_view_with_unchanged_mtime():
    script = Path(__file__).with_name("javascript") / "preview_refresh.browser.cjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def test_sheet_preview_and_large_view():
    script = Path(__file__).with_name("javascript") / "preview_sheet.browser.cjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def test_notebook_patch_archive_and_record_previews():
    script = Path(__file__).with_name("javascript") / "preview_structured.browser.cjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
